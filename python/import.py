"""Generate the metadata index from S3 and validate it.

Reads RDLS metadata JSON files from the bucket, builds a metadata.json
index, and validates UI-critical fields, resource format, URL reachability
and S3 object naming consistency. All output goes through logging.
"""

import argparse
import json
import logging
import os
import ssl
import sys
import urllib.request
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

import boto3
from dotenv import load_dotenv

load_dotenv()


logger = logging.getLogger("grma_import")


@dataclass
class ValidationError:
    """A hard failure found by validation."""
    label: str
    message: str


@dataclass
class ValidationWarning:
    """A non-blocking issue found by validation."""
    label: str
    message: str


def render_error(error: ValidationError) -> str:
    return f"[{error.label}] {error.message}"


def render_warning(warning: ValidationWarning) -> str:
    return f"[{warning.label}] {warning.message}"


def write_step_summary(errors: List[ValidationError], warnings: List[ValidationWarning], total: int) -> None:
    """Append a markdown validation summary to $GITHUB_STEP_SUMMARY, when set."""
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        return
    lines = ["## Metadata validation", "", f"{total} entries processed.", ""]
    if errors:
        lines += [f"### Errors ({len(errors)})", ""]
        lines += [f"- {render_error(error)}" for error in errors]
        lines.append("")
    if warnings:
        lines += [f"### Warnings ({len(warnings)})", ""]
        lines += [f"- {render_warning(warning)}" for warning in warnings]
        lines.append("")
    if not errors and not warnings:
        lines.append("No errors or warnings found.")
    with open(summary_path, "a", encoding="utf-8") as summary:
        summary.write("\n".join(lines) + "\n")


def strip_zip(filename: str) -> str:
    """Return the filename without its .zip suffix, if present."""
    if filename.endswith(".zip"):
        return filename[:-4]
    return filename


def strip_rdls_prefix(dataset_key: str) -> str:
    """Remove the rdls_/RDLS_ prefix from a dataset key, if present."""
    if dataset_key[:5].lower() == "rdls_":
        return dataset_key[5:]
    return dataset_key


def build_s3_key_map(bucket_name: str) -> Dict[str, str]:
    """Map lowercased dataset key (no .zip) to the actual S3 object key."""
    s3_client = boto3.client("s3")
    paginator = s3_client.get_paginator("list_objects_v2")
    mapping: Dict[str, str] = {}
    for page in paginator.paginate(Bucket=bucket_name, Prefix="datasets/"):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith(".zip"):
                continue
            dataset_key = strip_zip(key[len("datasets/"):])
            mapping[dataset_key.lower()] = key
    return mapping


def find_s3_object(dataset_filename: str, dataset_key_map: Dict[str, str]) -> Optional[str]:
    """Find the actual S3 object key for a dataset filename.

    Tolerates case differences and separator differences (hyphen vs
    underscore) because the constructed download_url may not match the
    S3 object exactly.
    """
    dataset_key = strip_zip(dataset_filename).lower()
    actual_key = dataset_key_map.get(dataset_key)
    if actual_key is not None:
        return actual_key
    normalized = strip_zip(dataset_filename).replace("-", "_")
    for key_lower, key in dataset_key_map.items():
        if key_lower.replace("-", "_") == normalized:
            return key
    return None


def fetch_zip_stats(bucket_name: str, dataset_key_map: Dict[str, str]) -> Dict[str, Tuple[int, str]]:
    """Return {dataset_key: (size_bytes, last_modified)} for each .zip object."""
    stats: Dict[str, Tuple[int, str]] = {}
    s3_client = boto3.client("s3")
    for dataset_key, zip_key in dataset_key_map.items():
        try:
            head = s3_client.head_object(Bucket=bucket_name, Key=zip_key)
            last_modified = head["LastModified"].strftime("%Y-%m-%d %H:%M:%S")
            stats[dataset_key] = (head["ContentLength"], last_modified)
        except Exception:
            pass
    return stats


def http_status(url: str) -> Optional[int]:
    """Return the HTTP status code for a HEAD request to url, or None on failure."""
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=5, context=ctx) as response:
            return response.status
    except Exception:
        return None


def check_urls_concurrent(urls: List[str], max_workers: int = 10) -> Dict[str, Optional[int]]:
    """Check multiple URLs concurrently via HEAD requests.

    Returns a dict mapping url -> status code (or None on failure/timeout).
    """
    results: Dict[str, Optional[int]] = {}
    if not urls:
        return results
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_url = {executor.submit(http_status, url): url for url in urls}
        for future in as_completed(future_to_url):
            url = future_to_url[future]
            try:
                results[url] = future.result()
            except Exception:
                results[url] = None
    return results


def setup_logging(log_path: Optional[str] = None) -> None:
    """Configure logging to stderr (or to log_path when given)."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if log_path is not None:
        handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        logging.getLogger().addHandler(handler)


def _name_value(value: Any) -> str:
    """Convert a name, named object, or list of names into searchable text."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        name = value.get("name") or value.get("title") or value.get("organization")
        return _name_value(name) if name else ""
    if isinstance(value, list):
        return ", ".join(filter(None, (_name_value(item) for item in value)))
    return ""


def extract_properties(metadata: Dict[str, Any], key: str, bucket_name: str) -> Dict[str, Any]:
    """Extract specific properties from a metadata JSON file.

    download_url is constructed strictly from the metadata key following the
    RDLS naming convention per README.md. No S3 lookup is performed here.
    """
    project = metadata.get("project_name") or metadata.get("project")
    creator = (
        metadata.get("creator_name")
        or metadata.get("creator")
        or metadata.get("creators")
    )
    spatial = metadata.get("spatial") or {}
    spatial_scale = (
        metadata.get("spatial_scale")
        or spatial.get("scale")
        or spatial.get("spatial_scale")
        or spatial.get("spatial_resolution")
        or spatial.get("resolution")
    )

    dataset_key = key.removeprefix("metadata/").removesuffix(".json")
    dataset_key = strip_rdls_prefix(dataset_key)

    region = os.getenv("AWS_DEFAULT_REGION", "eu-west-2")
    download_url = f"https://{bucket_name}.s3.{region}.amazonaws.com/datasets/{dataset_key}.zip"

    entry = {
        "download_url": download_url,
        "metadata_url": f"https://{bucket_name}.s3.{region}.amazonaws.com/{key}",
        "id": metadata.get("id"),
        "title": metadata.get("title"),
        "project_name": _name_value(project),
        "creator_name": _name_value(creator),
        "risk_data_type": metadata.get("risk_data_type"),
        "description": metadata.get("description"),
        "details": metadata.get("details"),
        "license": metadata.get("license"),
        "spatial_scale": _name_value(spatial_scale),
        "resources": metadata.get("resources", []),
    }

    return entry


def create_metadata_index(bucket_name: str, metadata_list: List[Dict[str, Any]]) -> None:
    """Upload the combined metadata.json file to the S3 bucket root."""
    s3_client = boto3.client("s3")

    combined_metadata = {
        "version": "1.0",
        "count": len(metadata_list),
        "objects": metadata_list
    }

    metadata_json = json.dumps(combined_metadata, indent=2, default=str)

    try:
        s3_client.put_object(
            Bucket=bucket_name,
            Key="metadata.json",
            Body=metadata_json,
            ContentType="application/json"
        )
        logger.info("Successfully uploaded metadata.json (%d entries)", len(metadata_list))
    except Exception as e:
        logger.error("Error uploading metadata.json: %s", e)


def read_metadata_files(bucket_name: str, metadata_prefix: str = "metadata/") -> List[Dict[str, Any]]:
    """Read all JSON files from the metadata directory in an S3 bucket."""
    s3_client = boto3.client("s3")
    metadata_objects: List[Dict[str, Any]] = []

    try:
        paginator = s3_client.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=bucket_name, Prefix=metadata_prefix)

        for page in pages:
            if "Contents" not in page:
                continue

            for obj in page["Contents"]:
                key = obj["Key"]

                if key == metadata_prefix or not key.endswith(".json"):
                    continue

                try:
                    response = s3_client.get_object(Bucket=bucket_name, Key=key)
                    raw_bytes = response["Body"].read()
                    # Strip any UTF-8 BOM (sometimes multiple)
                    while raw_bytes.startswith(b'\xef\xbb\xbf'):
                        raw_bytes = raw_bytes[3:]
                    file_content = raw_bytes.decode("utf-8")
                    file_data = json.loads(file_content)
                    datasets = file_data.get("datasets", [])
                    for dataset in datasets:
                        metadata_entry = extract_properties(dataset, key, bucket_name)
                        metadata_objects.append(metadata_entry)

                    logger.info("Processed: %s", key)

                except json.JSONDecodeError as e:
                    logger.error("Invalid JSON in %s: %s", key, e)
                except Exception as e:
                    logger.error("Error reading %s: %s", key, e)

        logger.info("Total metadata entries processed: %d", len(metadata_objects))
        return metadata_objects

    except Exception as e:
        logger.error("Error listing bucket contents: %s", e)
        return []


UI_REQUIRED_FIELDS = (
    "id", "title", "project_name", "creator_name",
    "risk_data_type", "description", "license",
    "spatial_scale", "resources", "metadata_url"
)


def validate_s3_consistency(metadata_objects: List[Dict[str, Any]], dataset_key_map: Dict[str, str], bucket_name: str = "") -> Tuple[List[ValidationError], Set[str]]:
    """Validate download_url against actual S3 objects.

    Returns (errors, known_issue_urls). known_issue_urls are download_urls
    that already have a case/separator mismatch diagnosed here, so they
    should be skipped by the concurrent HEAD checker to avoid duplicate errors.
    """
    errors: List[ValidationError] = []
    known_issue_urls: Set[str] = set()

    # Duplicate detection: count mismatch between metadata entries and .zip objects
    num_entries = len(metadata_objects)
    num_zips = len(dataset_key_map)
    if num_entries != num_zips:
        errors.append(ValidationError(
            "<unknown>",
            f"Number of metadata entries ({num_entries}) does not match number of .zip objects ({num_zips}) in S3 bucket {bucket_name}."
        ))

    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        download_url = entry.get("download_url", "")
        if not download_url or "/datasets/" not in download_url:
            continue
        dataset_filename = download_url.split("/datasets/", 1)[1]
        actual_key = find_s3_object(dataset_filename, dataset_key_map)

        if actual_key is None:
            errors.append(ValidationError(
                label,
                "download_url does not match any S3 object."
                f"\n  Expected URL: {download_url}"
                f"\n\n  Proposed fix: ensure dataset ZIP 'datasets/{dataset_filename}' exists in bucket {bucket_name}."
            ))
        elif actual_key != f"datasets/{dataset_filename}":
            actual_filename = actual_key[len("datasets/"):]
            known_issue_urls.add(download_url)
            expected_no_ext = strip_zip(dataset_filename)
            actual_no_ext = strip_zip(actual_filename)
            metadata_url = entry.get("metadata_url", "")
            json_key = urlparse(metadata_url).path.lstrip("/") if metadata_url else "<unknown>"
            # Case-only mismatch
            if (len(expected_no_ext) == len(actual_no_ext) and
                all(a.lower() == b.lower() for a, b in zip(expected_no_ext, actual_no_ext))):
                zip_target = actual_key.lower()
                json_target = json_key.lower()
                msg = (
                    "Rename the following files:\n"
                    f"  ZIP:  s3://{bucket_name}/{actual_key}\n"
                    f"        -> s3://{bucket_name}/{zip_target}\n"
                    f"  JSON: s3://{bucket_name}/{json_key}\n"
                    f"        -> s3://{bucket_name}/{json_target}\n"
                )
                errors.append(ValidationError(label, msg))
            # Separator-only mismatch (normalize - and _)
            elif (expected_no_ext.replace("-", "_").lower() == actual_no_ext.replace("-", "_").lower() and
                  len(expected_no_ext) == len(actual_no_ext)):
                json_target = json_key.replace("grma-", "grma_")
                msg = (
                    "Rename the following files:\n"
                    f"  ZIP:  s3://{bucket_name}/{actual_key}   (correct as-is, no change needed)\n"
                    f"  JSON: s3://{bucket_name}/{json_key}\n"
                    f"        -> s3://{bucket_name}/{json_target}\n"
                )
                errors.append(ValidationError(label, msg))
            else:
                msg = (
                    "Rename the following files:\n"
                    f"  ZIP:  s3://{bucket_name}/{actual_key}\n"
                    f"  JSON: s3://{bucket_name}/{json_key}\n"
                )
                errors.append(ValidationError(label, msg))

    # Extra zips in S3 with no metadata JSON referencing them
    referenced: Set[str] = set()
    for entry in metadata_objects:
        download_url = entry.get("download_url", "")
        if not download_url or "/datasets/" not in download_url:
            continue
        dataset_filename = download_url.split("/datasets/", 1)[1]
        referenced.add(strip_zip(dataset_filename).lower())
    for zip_key in dataset_key_map:
        if zip_key not in referenced:
            errors.append(ValidationError(
                "<unknown>",
                f"Zip file in S3 has no metadata JSON: s3://{bucket_name}/{dataset_key_map[zip_key]}"
            ))
    return errors, known_issue_urls


def validate_urls(metadata_objects: List[Dict[str, Any]], known_issue_urls: Set[str]) -> List[ValidationError]:
    """Check metadata_url and clean download_url via concurrent HEAD requests."""
    errors: List[ValidationError] = []
    urls_to_check: List[str] = []
    url_context: Dict[str, Tuple[str, str]] = {}

    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        metadata_url = entry.get("metadata_url", "")
        if metadata_url and metadata_url not in url_context:
            urls_to_check.append(metadata_url)
            url_context[metadata_url] = (label, "metadata_url")
        download_url = entry.get("download_url", "")
        if download_url and download_url not in known_issue_urls and download_url not in url_context:
            urls_to_check.append(download_url)
            url_context[download_url] = (label, "download_url")

    if not urls_to_check:
        return errors

    logger.info("Checking %d URLs via HEAD (concurrent)...", len(urls_to_check))
    status_map = check_urls_concurrent(urls_to_check)
    for url, status in status_map.items():
        if status != 200:
            label, field = url_context[url]
            errors.append(ValidationError(label, f"{field} not 200 ({status}): {url}"))
    return errors


def validate_ui_fields(metadata_objects: List[Dict[str, Any]]) -> List[ValidationError]:
    """Ensure all UI-critical fields are present and non-empty."""
    errors: List[ValidationError] = []
    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        for field in UI_REQUIRED_FIELDS:
            if not entry.get(field):
                errors.append(ValidationError(label, f"missing UI-critical field: {field}"))
    return errors


def validate_risk_data_types(metadata_objects: List[Dict[str, Any]]) -> List[ValidationError]:
    """Ensure risk_data_type is a non-empty list or string."""
    errors: List[ValidationError] = []
    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        rt = entry.get("risk_data_type")
        if not isinstance(rt, (list, str)) or (isinstance(rt, list) and not rt):
            errors.append(ValidationError(label, f"risk_data_type has unexpected type/empty: {type(rt).__name__}"))
    return errors


def validate_resources(metadata_objects: List[Dict[str, Any]]) -> Tuple[List[ValidationError], List[ValidationWarning]]:
    """Validate resource objects: format required, plus RDLS id/title warnings."""
    errors: List[ValidationError] = []
    warnings: List[ValidationWarning] = []
    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        resources = entry.get("resources") or []
        if not isinstance(resources, list):
            warnings.append(ValidationWarning(label, "resources is not a list"))
            continue
        for idx, res in enumerate(resources):
            if not isinstance(res, dict):
                warnings.append(ValidationWarning(label, f"resources[{idx}] is not an object"))
                continue
            if not res.get("format"):
                errors.append(ValidationError(label, f"resources[{idx}] missing UI field: format"))
            # RDLS: resource should have title or id
            if not (res.get("title") or res.get("id")):
                warnings.append(ValidationWarning(label, f"RDLS: resources[{idx}] missing 'title' and 'id'"))
            if not res.get("description"):
                warnings.append(ValidationWarning(label, f"RDLS: resources[{idx}] missing 'description'"))
    return errors, warnings


def validate_rdls_schema(metadata_objects: List[Dict[str, Any]]) -> List[ValidationWarning]:
    """Collect remaining RDLS schema warnings that don't break this UI."""
    warnings: List[ValidationWarning] = []
    for entry in metadata_objects:
        label = entry.get("id") or "<unknown>"
        if not entry.get("description"):
            warnings.append(ValidationWarning(label, "RDLS: missing 'description'"))
        if not entry.get("license"):
            warnings.append(ValidationWarning(label, "RDLS: missing 'license'"))
        if not entry.get("spatial_scale"):
            warnings.append(ValidationWarning(label, "RDLS: missing 'spatial'/'spatial.scale'"))
    return warnings


def main() -> None:
    """Orchestrate metadata reading, index generation, and validation."""
    parser = argparse.ArgumentParser(description="GRMA Metadata Index Generator")
    parser.add_argument("--dry-run", action="store_true",
                        help="Generate metadata.json and logs without uploading to S3")
    args = parser.parse_args()

    log_path: Optional[str] = None
    if args.dry_run:
        # Mirror all output to metadata_log.txt so dry-run logs are available
        # locally (CI's tee only captures output in GitHub Actions).
        log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "metadata_log.txt")
    setup_logging(log_path)

    bucket_name = os.getenv("BUCKET_NAME")
    if not bucket_name:
        logger.error("BUCKET_NAME not set in .env file")
        sys.exit(1)

    logger.info("Starting metadata index generation for bucket: %s", bucket_name)

    metadata_objects = read_metadata_files(bucket_name)
    if not metadata_objects:
        logger.error("No metadata files found or an error occurred")
        sys.exit(1)

    dataset_key_map = build_s3_key_map(bucket_name)

    # Attach zip size and last-modified date to each dataset entry
    zip_stats = fetch_zip_stats(bucket_name, dataset_key_map)
    for entry in metadata_objects:
        download_url = entry.get("download_url", "")
        if "/datasets/" not in download_url:
            continue
        dataset_filename = download_url.split("/datasets/", 1)[1]
        actual_key = find_s3_object(dataset_filename, dataset_key_map)
        if actual_key is None:
            logger.warning("No zip found for %s", dataset_filename)
            continue
        dataset_key = strip_zip(actual_key[len("datasets/"):]).lower()
        if dataset_key in zip_stats:
            size, last_modified = zip_stats[dataset_key]
            entry["zip_size"] = size
            entry["zip_last_modified"] = last_modified
        else:
            logger.warning("No zip stats found for %s", dataset_key)
    logger.info("Fetched zip stats for %d/%d entries", len(zip_stats), len(dataset_key_map))

    if not args.dry_run:
        create_metadata_index(bucket_name, metadata_objects)
        logger.info("Metadata index generation complete!")
    else:
        combined = {
            "version": "1.0",
            "count": len(metadata_objects),
            "objects": metadata_objects
        }
        local_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "metadata_local.json")
        with open(local_path, "w", encoding="utf-8") as f:
            json.dump(combined, f, indent=2, default=str)
        logger.info("Dry-run: wrote %s (%d entries) — no upload performed", local_path, len(metadata_objects))

    logger.info("Validating metadata.json")
    s3_errors, known_issue_urls = validate_s3_consistency(metadata_objects, dataset_key_map, bucket_name)
    url_errors = validate_urls(metadata_objects, known_issue_urls)
    ui_errors = validate_ui_fields(metadata_objects)
    risk_errors = validate_risk_data_types(metadata_objects)
    resource_errors, resource_warnings = validate_resources(metadata_objects)
    rdls_warnings = validate_rdls_schema(metadata_objects)

    errors = s3_errors + url_errors + ui_errors + risk_errors + resource_errors
    warnings = resource_warnings + rdls_warnings

    if warnings:
        logger.warning("Validation warnings (%d):", len(warnings))
        for warning in warnings:
            logger.warning(render_warning(warning))

    write_step_summary(errors, warnings, len(metadata_objects))

    if errors:
        logger.error("Validation errors (%d):", len(errors))
        for error in errors:
            logger.error(render_error(error))
        logger.error("Validation failed — exiting with error.")
        sys.exit(1)

    logger.info("Validation passed (all URLs 200, UI fields present).")


if __name__ == "__main__":
    main()

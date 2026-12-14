# GRMA Data Portal

**Static website** on Amazon S3 serving public datasets under the **Risk Data Library Standard (RDLS)**. Dataset metadata follows RDLS as required by the Terms of Reference (TOR).

## Prerequisites
- Python **3.13** (stable)
- S3 bucket `grma-data` with versioning enabled
- Credentials in `python/.env`:

  ```text
  AWS_ACCESS_KEY_ID=<your-key>
  AWS_SECRET_ACCESS_KEY=<your-secret>
  BUCKET_NAME=grma-data
  ```

## Setup
```bash
git clone https://github.com/lydiascarf/grma-data.git
cd grma-data
cd python
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Upload new data

Datasets are uploaded, edited, or deleted by uploading, editing, or deleting files in the S3 bucket. CI catches these changes on a weekly basis and updates the live site.

Be mindful of the following gotchas:
- Only create/update the two directories/files; do **not** touch anything else.
- Metadata and dataset filenames should be all lowercase (the import pipeline is case sensitive)
- Be careful to use a dash following the `<risk_data_type>` filename component and underscores elsewhere in the filename

| Item | Location | Format |
|---|---|---|
| Metadata (JSON) | `grma-data/metadata/rdls_<risk_data_type>-<iso3_country_code>_grma_<component>.json` | JSON file |
| Data (ZIP) | `grma-data/datasets/<risk_data_type>-<iso3_country_code>_grma_<component>.zip` | ZIP archive |

**Filename components**
- `<risk_data_type>` – abbreviated codeword (hzd, exp, lss, vln…)
- `<iso3_country_code>` – ISO‑3166 three letters (e.g. `cri`, `mdg`)
- `<component>` – dataset name (e.g. agriculture, flood, seismic)

Example:
```
metadata/rdls_exp-cri_grma_agriculture.json
datasets/exp-cri_grma_agriculture.zip
```

**Metadata file** – one JSON per dataset, can be generated using the [RDL Metadata Editor](https://gfdrr.github.io/CCDR-tools/_static/RDL_MDE.html) to guarantee that metadata is valid according to the [RDLS schema](https://docs.riskdatalibrary.org/en/stable/rdl/what/#the-rdls-schema)

**Data folder** – ZIP holding resource objects

The [**Run metadata script & validate** step](https://github.com/lydiascarf/grma-data/actions/workflows/ci.yml) handles the import, writes logs, appends a markdown summary to `$GITHUB_STEP_SUMMARY`. Artifacts (`metadata-logs-<run_id>`) hold `metadata_log.txt` and are available on the workflow log page. On the linked page, you can also manually run this workflow if you don't want to wait until the end of the week. If you don't have access to the "Run workflow" button on this page, add an issue to this repository requesting the appropriate permissions.

## Validating locally before import
```bash
cd python && .venv/bin/python import.py --dry-run
```
Writes `python/metadata_log.txt` and `python/metadata_local.json` (neither is committed). Inspect `metadata_log.txt`: each file gets a `Processed:` line; at the end you see validation results. **Exit code 0** = all checks passed; non‑zero = remaining errors/warnings. Re‑run until clean.

## Upload index.html
The `python/upload.py` script uploads `index.html` to S3 when `index.html` changes (see `upload.yml`). On push to `main`, GitHub Actions triggers `upload.yml`, rebuilding the site. Never edit S3 files manually; the workflow manages them. After `index.html` is updated, the portal refreshes on the next bucket refresh (seconds–minutes).

## Troubleshooting common errors
- **Case mismatch** (e.g. `hzd-mdg_grma_…` vs S3 object `hzd-MDG_grma_…`): rename S3 object to match exactly
- **Separator mismatch** (hyphen vs underscore): filename component parts are opinionated about where to use underscores versus dashes; rename files accordingly
- **Missing UI‑critical field** (`id`, `title`, …): fill the metadata JSON

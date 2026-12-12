# GRMA Data Portal

## Overview
The **GRMA Data Portal** is a static website hosted on Amazon S3 that provides public access to datasets from GRMA projects. Dataset metadata follows the **Risk Data Library Standard (RDLS)** as required by the Terms of Reference (TOR). Users can browse, search, filter, and download dataset ZIPs and associated metadata.

The repository contains:
* The static website for the portal
* Python utilities for importing metadata from S3 and uploading the homepage
* CI/CD workflows (GitHub Actions) that automate metadata indexing and deployment


## Guide on how to get set up using this repository

1. **Clone the repository**
   ```bash
   git clone https://github.com/lydiascarf/grma-data.git
   cd grma-data
   ```

2. **Set up a Python virtual environment** (inside `python/`)
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r python/requirements.txt
   ```

3. **Create `python/.env` file** (never commit — it is git‑ignored)
   ```text
   AWS_ACCESS_KEY_ID=<your-key>
   AWS_SECRET_ACCESS_KEY=<your-secret>
   AWS_DEFAULT_REGION=eu-west-2
   BUCKET_NAME=grma-data
   ```


## Guide on how to upload new data

### Rules for filenames and paths
* **Metadata file**: `rdls_<risk_data_type>-<iso3_country_code>_grma_<component>.json`, stored under `grma-data/metadata/` as a **JSON file**, e.g. `grma-data/metadata/rdls_exp-cri_grma_agriculture.json`
* **Data folder**: `<risk_data_type>-<iso3_country_code>_grma_<component>/`, stored under `grma-data/datasets/` as a **ZIP archive**, e.g. `grma-data/datasets/exp-cri_grma_agriculture.zip`
* **Abbreviated [Risk Data Type](https://docs.riskdatalibrary.org/en/stable/reference/codelists/#risk-data-type)** must appear in every dataset name (e.g. hzd, exp, lss, vln)
* **[ISO‑3 country code](https://en.wikipedia.org/wiki/List_of_ISO_3166_country_codes)** must appear in every dataset name (e.g. `cri` = Costa Rica, `mdg` = Madagascar)
* **One metadata file per dataset** — no nested folder structures inside S3
* **No arbitrary filenames** — follow the pattern exactly
* **Do not upload datasets without corresponding RDLS metadata**

### Making sure your metadata files are valid
* Create the metadata files using the [RDL Metadata Editor](https://gfdrr.github.io/CCDR-tools/_static/RDL_MDE.html) in order to generate them in the correct schema

### Notes on how to — and how not — to make updates
#### Version control for S3
S3 versioning is enabled, so prior versions and deleted files will persist in case of edits made in error. This incurs storage costs per version, so be mindful if the number of datasets or the frequency of edits starts to increase. To restore or delete old/deleted versions, use the S3 Console (see [ documentation](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html))

#### How to add, edit, or delete datasets
  * Make the changes you need to make in the S3 bucket in `grma-data/metadata/` and `grma-data/datasets/`
  * Do not manually update any other files. The rest of the bucket is indirectly managed through GitHub Actions
  * **Scheduled**: The metadata index will be re-generated automatically from the files stored in S3 every Monday at midnight UTC, as configured in `.github/workflows/ci.yml`
  * **Manual** If you would like to update the live site in advance of this, you can manually trigger the import script via the **Run Workflow** button [here](https://github.com/lydiascarf/grma-data/actions/workflows/ci.yml)
    * **No access to trigger?**: If you don’t have permission to run the workflow manually, [create an issue](https://github.com/lydiascarf/grma-data/issues/new) requesting access or a manual run; see [GitHub docs on workflow run permissions](https://docs.github.com/en/actions/managing-workflow-runs/managing-workflow-runs-and-re-runs)
  * **Re‑enabling if disabled**: GitHub may periodically disable the workflow if it hasn't been triggered in a while. If the scheduled job stops or you get an e-mail saying it will stop, you can re-enable the workflow [here](https://github.com/lydiascarf/grma-data/actions/workflows/ci.yml)


## Guide on how to update the live site

#### Workflow for updating the static site files
  * Make pull requests against this repository's `main` branch
  * Do not manually update files in the S3 bucket
  * **On push** If changes are pushed to `main`, the workflow [upload.yml](https://github.com/lydiascarf/grma-data/actions/workflows/upload.yml) will be triggered, deploying the new site
  * After `index.html` is updated, the portal reflects the new homepage the next time the bucket is refreshed (typically within seconds to a few minutes)

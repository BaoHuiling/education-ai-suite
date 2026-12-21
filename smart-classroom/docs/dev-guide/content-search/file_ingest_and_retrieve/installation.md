# Content Search Feature

This file shows steps to set up and run content search feature.
For full develop guide and API Reference, please see the [API Reference](../Content_search_API.md).

## Setup

### Prerequisites

- **Python 3.12** — verified on Windows: https://www.python.org/downloads/

### Install Python Dependencies

Content Search shares the base Smart Classroom environment: the `smartclassroom`
virtual environment next to `smart-classroom/Windows`. Create it with
`setup-smart-classroom.ps1`, or by hand from `smart-classroom`:

```powershell
python -m venv smartclassroom
smartclassroom\Scripts\activate
cd Windows
python -m pip install --upgrade pip
pip install --upgrade -r requirements.txt
```

#### LibreOffice (Optional)

Required only if you need to ingest legacy **.doc/.ppt/.xls** documents; modern formats (`.docx`, `.pptx`, `.xlsx`) do not need it.

LibreOffice setup (install, add `soffice` to `PATH`, and verify) is documented once in the user guide — see [Install LibreOffice](../../../user-guide/advanced-setup-guide.md#install-libreoffice-optional-feature-dependent). The same `soffice` executable also powers PDF report export.

## Start service

```powershell
# 1. Optional: set proxy if needed
$env:https_proxy="<your_https_proxy>"
$env:http_proxy="<your_http_proxy>"

# 2. Under content_search folder, with the base environment activated
python .\start_services.py
```

`start_services.py` will:

1. Start Video Preprocess on port `8001`
2. Start VLM on port `9900`
3. Start the File Ingest & Retrieve server on port `9990`, which also opens the
   vector database (LanceDB, embedded; data in `./data/lance_data`)

All settings (ports, credentials, paths) are read from `../config.yaml`.

---

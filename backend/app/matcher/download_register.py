"""
Downloads the UK Charity Commission bulk register data files.

Run once (or whenever you want fresh data — the Commission updates
the register monthly). Files land in data/raw/.

These files are large (several hundred MB total). Download takes
a few minutes on a normal connection.
"""

import zipfile
from pathlib import Path

import httpx

# -----------------------------------------------------------
# Charity Commission bulk data download URLs
# Source: https://register-of-charities.charitycommission.gov.uk
# -----------------------------------------------------------

BASE_URL = "https://ccewuksprdoneregsadata1.blob.core.windows.net/data/json"

FILES = {
    "publicextract.charity.zip": "Basic charity info (name, address, status)",
    "publicextract.charity_annual_return_history.zip": "Annual income/spend history",
    "publicextract.charity_classification.zip": "What each charity does (cause codes)",
    "publicextract.charity_area_of_operation.zip": "Where each charity operates",
    "publicextract.charity_trustee.zip": "Current trustees per charity",
}

# Where to save downloaded files
RAW_DIR = Path("data/raw")
RAW_DIR.mkdir(parents=True, exist_ok=True)


def download_file(filename: str, description: str) -> None:
    """Download one file from the Charity Commission with progress."""
    url = f"{BASE_URL}/{filename}"
    output_path = RAW_DIR / filename
    extracted_path = RAW_DIR / filename.replace(".zip", ".json")

    print(f"\nDownloading: {filename}")
    print(f"  ({description})")

    if extracted_path.exists():
        size_mb = extracted_path.stat().st_size / 1024 / 1024
        print(f"  Already extracted as {extracted_path.name} ({size_mb:.1f} MB) - skipping")
        return

    if output_path.exists():
        size_mb = output_path.stat().st_size / 1024 / 1024
        print(f"  Already downloaded ({size_mb:.1f} MB) - skipping download")
        return

    with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as response:
        response.raise_for_status()
        total_bytes = int(response.headers.get("content-length", 0))

        with open(output_path, "wb") as f:
            downloaded = 0
            for chunk in response.iter_bytes(chunk_size=8192):
                f.write(chunk)
                downloaded += len(chunk)

                if total_bytes:
                    percent = (downloaded / total_bytes) * 100
                    mb_done = downloaded / 1024 / 1024
                    mb_total = total_bytes / 1024 / 1024
                    print(
                        f"\r  {percent:5.1f}% ({mb_done:6.1f} / {mb_total:6.1f} MB)",
                        end="",
                        flush=True,
                    )

    print()  # newline after progress
    print(f"  Saved to {output_path}")


def extract_zip(filename: str) -> None:
    """Extract a downloaded zip into data/raw/, then delete the zip."""
    zip_path = RAW_DIR / filename
    if not zip_path.exists():
        # Either never downloaded, or already extracted+cleaned on a previous run.
        return

    with zipfile.ZipFile(zip_path, "r") as zf:
        extracted = zf.namelist()
        zf.extractall(RAW_DIR)
        for name in extracted:
            print(f"  Extracted: {name}")

    # Delete the zip now that extraction succeeded - keeps data/raw/ lean
    # and lets the script skip cleanly if re-run.
    zip_path.unlink()
    print(f"  Removed zip: {filename}")


def main() -> None:
    print("=" * 60)
    print("UK CHARITY COMMISSION REGISTER DOWNLOADER")
    print("=" * 60)
    print(f"Output folder: {RAW_DIR.resolve()}")

    for filename, description in FILES.items():
        download_file(filename, description)
        extract_zip(filename)

    print("\n" + "=" * 60)
    print("DONE")
    print("=" * 60)
    print("Files in data/raw/:")
    for path in sorted(RAW_DIR.iterdir()):
        size_mb = path.stat().st_size / 1024 / 1024
        print(f"  {path.name}  ({size_mb:.1f} MB)")


if __name__ == "__main__":
    main()

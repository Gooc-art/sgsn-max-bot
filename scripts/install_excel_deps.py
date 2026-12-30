"""Install the pinned pure-Python Excel dependencies beside the bot."""
import hashlib
import io
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://files.pythonhosted.org/packages/"
WHEELS = {
    "c0/da/977ded879c29cbd04de313843e76868e6e13408a94ed6b987245dc7c8506/openpyxl-3.1.5-py2.py3-none-any.whl":
        "5282c12b107bffeef825f4617dc029afaf41d0ea60823bbb665ef3079dc79de2",
    "c1/8b/5fe2cc11fee489817272089c4203e679c63b570a5aaeb18d852ae3cbba6a/et_xmlfile-2.0.0-py3-none-any.whl":
        "7a91720bc756843502c3b7504c77b8fe44217c85c537d85037f0f536151b2caa",
}


def main() -> None:
    target = Path(sys.argv[1])
    fingerprint = "\n".join(WHEELS.values())
    marker = target / ".verified-wheels"
    if marker.is_file() and marker.read_text() == fingerprint:
        return
    with tempfile.TemporaryDirectory(prefix="sgsn-xlsx-", dir=target.parent) as temp:
        staging = Path(temp) / "packages"
        for name, digest in WHEELS.items():
            with urllib.request.urlopen(BASE + name, timeout=15) as response:
                data = response.read(2 * 1024**2)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError("Unexpected Excel dependency digest")
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                archive.extractall(staging)
        (staging / marker.name).write_text(fingerprint)
        if target.exists():
            target.rename(Path(temp) / "previous")
        staging.rename(target)


if __name__ == "__main__":
    main()

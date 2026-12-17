"""Build a reproducible zipapp from a fixed list. No recursive copying."""
import re
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent
target = root/'Bellhaven.pyz'
files = '__main__.py adapter.py directory.py matching.py ledger.py approval.py web.py runner.py config.toml daily.yml schedule.ps1 README.md'.split()
with zipfile.ZipFile(target,'w') as package:
    for name in files:
        text = (root/name).read_text(encoding='utf8')
        if name=='config.toml':
            assert 'bellhaven_parent_id = "0015QAPLGS3FVYEEEM"' in text
            assert 'label = "LIVE"' in text and 'token_env = "BELLHAVEN_CRM_TOKEN"' in text
        scan = text.replace('bellhaven_parent_id = "0015QAPLGS3FVYEEEM"', '', 1) if name=='config.toml' else text
        if re.search(r'\b00[13][A-Z0-9]{15}\b',scan):
            raise ValueError('Record ID in '+name)
        package.writestr(zipfile.ZipInfo(name),text,compress_type=zipfile.ZIP_DEFLATED)
with zipfile.ZipFile(target) as package:
    assert package.namelist()==files and package.testzip() is None
print(target,target.stat().st_size,'bytes')


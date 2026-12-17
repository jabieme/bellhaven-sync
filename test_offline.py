"""No network, CRM records or real credentials required."""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import tomllib
import unittest
from unittest.mock import patch
import zipfile

import launch
from adapter import CRM, LIVE, windows_token
from directory import name_key, street_key
from matching import billed


class Distribution(unittest.TestCase):
    def test_package(self):
        with zipfile.ZipFile(launch.APP) as z:
            self.assertIsNone(z.testzip())
            cfg = tomllib.loads(z.read('config.toml').decode())
            self.assertEqual(cfg['crm']['bellhaven_parent_id'], '0015QAPLGS3FVYEEEM')
            self.assertEqual(cfg['crm']['base_url'], LIVE)
            for name in z.namelist():
                self.assertEqual(name,Path(name).name)
                data=z.read(name).decode()
                scan=data.replace('bellhaven_parent_id = "0015QAPLGS3FVYEEEM"', '', 1) if name=='config.toml' else data
                self.assertFalse(re.search(r'\bbh_[A-Za-z0-9_-]{12,}|\b00[13][A-Z0-9]{15}\b',scan))
                self.assertEqual(data,(launch.HOME/name).read_text(encoding='utf8'))
                if name.endswith('.py'):
                    compile(data,name,'exec')

    def test_initialization(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,clear=False):
            folder=Path(tmp)
            token=secrets.token_hex(16)
            os.environ['BELLHAVEN_DATA_DIR']=tmp
            os.environ['BELLHAVEN_CRM_TOKEN']=token
            os.environ.pop('GITHUB_WORKSPACE',None)
            with patch('builtins.input',side_effect=AssertionError('Unexpected setup prompt')):
                launch.setup(folder)
            text=(folder/'config.toml').read_text(encoding='utf8')
            self.assertNotIn(token,text)
            cfg=tomllib.loads(text)['crm']
            self.assertEqual(cfg['bellhaven_parent_id'],'0015QAPLGS3FVYEEEM')
            self.assertFalse(list(folder.rglob('*.sqlite3')))
            client=CRM(cfg)
            for method,path in [('DELETE','/accounts'),('POST','/contacts'),('PATCH','/accounts')]:
                with self.assertRaises(ValueError):
                    client.check_method(method,LIVE+path,b'{}')
            readonly=CRM(cfg|dict(writes_enabled=False))
            with self.assertRaises(ValueError):
                readonly.check_method('POST',LIVE+'/accounts',b'{}')

    @unittest.skipUnless(os.name=='nt','Windows credential storage')
    def test_windows_storage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'key.dpapi'
            token=secrets.token_hex(24)
            launch.save_windows_key(path,token)
            self.assertNotIn(token,path.read_text())
            self.assertEqual(windows_token(path),token)

    def test_matching_rules(self):
        self.assertEqual(name_key('The Care Centre'), name_key('Care Center'))
        self.assertEqual(street_key('10 West Oak Street'),street_key('10 W Oak St'))
        for rev,ar in ((0,0),(1,0),(0,1),(1,1)):
            self.assertEqual(billed(dict(lifetime_revenue=rev,outstanding_ar=ar)),bool(rev and ar))


if __name__=='__main__':
    unittest.main()

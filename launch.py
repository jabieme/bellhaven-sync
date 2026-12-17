"""Local setup and launcher. Never write the API key to the repository."""
import getpass
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

HOME = Path(__file__).resolve().parent
APP = HOME / 'Bellhaven.pyz'


def save_windows_key(path, token):
    import ctypes as ct
    from ctypes import wintypes as wt

    class Blob(ct.Structure):
        _fields_ = [('size', wt.DWORD), ('data', ct.c_void_p)]

    raw = ct.create_string_buffer(token.encode('utf-16-le'))
    source = Blob(ct.sizeof(raw)-1, ct.addressof(raw))
    out = Blob()
    try:
        if not ct.windll.crypt32.CryptProtectData(ct.byref(source), None, None, None,
                                                  None, 1, ct.byref(out)):
            raise ValueError('Windows could not protect the key.')
        with path.open('x', encoding='ascii') as output:
            output.write(ct.string_at(out.data, out.size).hex())
    finally:
        ct.memset(raw, 0, ct.sizeof(raw))
        if out.data:
            ct.windll.kernel32.LocalFree(ct.c_void_p(out.data))


def setup(root):
    import tomllib
    settings = root / 'config.toml'
    if not settings.exists():
        subprocess.run([sys.executable, '-B', str(APP), 'init'], check=True)
    text = settings.read_text(encoding='utf-8-sig')
    cfg = tomllib.loads(text)['crm']
    if not cfg['bellhaven_parent_id']:
        # Fill a blank left by an earlier installer without replacing a custom ID.
        defaults = tomllib.loads((HOME/'config.toml').read_text(encoding='utf8'))
        parent = defaults['crm']['bellhaven_parent_id']
        if not re.fullmatch('[A-Z0-9]{18}', parent):
            raise ValueError('Check the parent account ID and try again.')
        updated, n = re.subn(r'(?m)^bellhaven_parent_id\s*=\s*""\s*$', 
                             f'bellhaven_parent_id = "{parent}"', text)
        if n != 1:
            raise ValueError('Set the parent ID in the private config.toml.')
        settings.write_text(updated, encoding='utf8')
    keyfile = root / 'crm.dpapi'
    if os.name == 'nt' and keyfile.is_file():
        return
    if os.environ.get('BELLHAVEN_CRM_TOKEN'):
        return
    if not sys.stdin.isatty():
        raise ValueError('Use an interactive terminal or set BELLHAVEN_CRM_TOKEN.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        token = getpass.getpass('CRM API key (hidden): ').strip()
    if len(token)<16 or not token.isascii() or not token.isprintable() or ' ' in token:
        raise ValueError('Invalid key format.')
    if os.name == 'nt' and input('Remember encrypted key for this Windows user? [y/N] ').lower()=='y':
        save_windows_key(keyfile,token)
    else:
        os.environ['BELLHAVEN_CRM_TOKEN'] = token


def main():
    if sys.version_info < (3,11):
        sys.exit('Python 3.11 or newer is required.')
    if not APP.is_file():
        sys.exit('Missing Bellhaven.pyz. Run python build.py first.')
    root = Path(os.environ.get('BELLHAVEN_DATA_DIR', HOME/'var')).resolve()
    setup(root)
    print('Open http://127.0.0.1:8787/ when ready. Keep this window open.',flush=True)
    return subprocess.call([sys.executable, '-B', str(APP), 'serve', '--scope', 'full'])


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit('Stopped.')
    except (OSError, ValueError, subprocess.CalledProcessError, getpass.GetPassWarning) as exc:
        sys.exit(str(exc))

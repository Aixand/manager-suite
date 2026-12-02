"""Check the approved Skill Manager payloads before publishing the prepared draft."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

proof = json.loads(Path(__file__).with_name('skill-beta1-release-evidence.json').read_text())
repository = 'Aixand/manager-suite'


def github(path):
    return json.loads(subprocess.check_output(['gh', 'api', f'repos/{repository}/{path}']))


def verify_draft(published):
    release = github(f"releases/{proof['releaseId']}")
    assert (release['tag_name'], release['target_commitish'], release['prerelease']) == (
        proof['tag'], proof['revision'], True)
    assert release['draft'] is not published
    assets = {asset['name']: asset for asset in release['assets']}
    assert assets.keys() == proof['native'].keys()
    for name, expected in proof['native'].items():
        asset = assets[name]
        assert (asset['state'], asset['size'], asset['digest']) == (
            'uploaded', expected['size'], 'sha256:' + expected['sha256']), name
    if published:
        assert github(f"git/ref/tags/{proof['tag']}")['object']['sha'] == proof['revision']


def verify_python_files():
    root = Path('python-dist')
    assert {entry.name for entry in root.iterdir()} == set(proof['python'])
    for name, expected in proof['python'].items():
        file = root / name
        assert file.stat().st_size == expected['size']
        assert hashlib.sha256(file.read_bytes()).hexdigest() == expected['sha256']


def verify_pypi():
    for attempt in range(36):
        try:
            url = f'https://pypi.org/pypi/aixand-skill-manager/0.1.0b1/json?verification={time.time_ns()}'
            with urlopen(url, timeout=15) as response:
                release = json.load(response)
            assert release['info']['version'] == '0.1.0b1'
            remote = {row['filename']: row for row in release['urls']}
            assert remote.keys() <= proof['python'].keys()
            for name, artifact in remote.items():
                assert (artifact['size'], artifact['digests']['sha256'], artifact['yanked']) == (
                    proof['python'][name]['size'], proof['python'][name]['sha256'], False), name
            if remote.keys() == proof['python'].keys():
                return
        except HTTPError as error:
            if error.code != 404:
                raise
        except URLError:
            if attempt == 35:
                raise
        time.sleep(5)
    raise RuntimeError('Both approved Python distributions must be visible on PyPI.')


mode = sys.argv[1]
if mode == 'draft':
    verify_draft(False)
elif mode == 'python-files':
    verify_python_files()
elif mode == 'pypi':
    verify_pypi()
elif mode == 'published':
    verify_draft(True)
else:
    raise ValueError(mode)
print(f'Verified Skill Manager {mode} evidence.')

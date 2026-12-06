"""Verify a development frontend against its installed immutable reactor artifact."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import subprocess
import shutil
import tarfile


def _served_cee_bundle(frontend: Path) -> str:
    """The CEE bundle filename a frontend stages: Workspace uses host-fonts when available."""
    hosted = 'cedar-embeddable-editor.host-fonts.js'
    if frontend.name == 'cedar-workspace' and (frontend / 'node_modules/cedar-embeddable-editor' / hosted).is_file():
        return hosted
    return 'cedar-embeddable-editor.js'


def current(cedar_home: Path, frontend: Path) -> bool:
    """Accept reactor installs only when provenance, artifact and served bytes all agree."""
    try:
        store = cedar_home / '.reactor'
        digest = json.loads((store / 'runtime.json').read_text())['packages']['cedar-embeddable-editor']
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            return False
        artifact = (store / 'artifacts' / (digest + '.tgz')).resolve()
        entry = json.loads((frontend / 'node_modules/.package-lock.json').read_text())['packages']['node_modules/cedar-embeddable-editor']
        resolved = entry.get('resolved', '')
        if not resolved.startswith('file:') or (frontend / resolved[5:]).resolve() != artifact:
            return False
        if hashlib.sha256(artifact.read_bytes()).hexdigest() != digest:
            return False
        bundle = _served_cee_bundle(frontend)
        with tarfile.open(artifact) as archive:
            expected = archive.extractfile('package/' + bundle).read()
        installed = frontend / 'node_modules/cedar-embeddable-editor' / bundle
        served = frontend / 'app/third_party_components/cedar-embeddable-editor' / bundle
        return installed.read_bytes() == expected == served.read_bytes()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError):
        return False


def sync(cedar_home: Path, frontend: Path, *, verify_only=False) -> None:
    """Install successful reactor outputs without changing tracked manifests or locks."""
    runtime = cedar_home / '.reactor/runtime.json'
    if not runtime.is_file():
        return
    selected = json.loads(runtime.read_text())['packages']
    manifest = json.loads((frontend / 'package.json').read_text())
    lock_path = frontend / 'node_modules/.package-lock.json'
    installed = json.loads(lock_path.read_text()).get('packages', {}) if lock_path.is_file() else {}
    specs = []
    needs_install = False
    stale_packages = []
    for section in ['dependencies', 'devDependencies', 'optionalDependencies']:
        for name in manifest.get(section, {}):
            digest = selected.get(name.rsplit('/', 1)[-1])
            if digest is None:
                continue
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ValueError('Invalid reactor artifact digest')
            artifact = (cedar_home / '.reactor/artifacts' / (digest + '.tgz')).resolve()
            if hashlib.sha256(artifact.read_bytes()).hexdigest() != digest:
                raise ValueError('Reactor artifact hash mismatch: ' + name)
            specs.append(name + '@file:' + str(artifact))
            resolved = installed.get('node_modules/' + name, {}).get('resolved', '')
            matches = resolved.startswith('file:') and (frontend / resolved[5:]).resolve() == artifact
            with tarfile.open(artifact) as archive:
                for member in archive.getmembers():
                    if not member.isfile():
                        continue
                    relative = Path(member.name)
                    if relative.parts[0] != 'package' or '..' in relative.parts:
                        raise ValueError('Invalid reactor package member')
                    local = frontend / 'node_modules' / name / Path(*relative.parts[1:])
                    if not local.is_file() or local.read_bytes() != archive.extractfile(member).read():
                        matches = False
            needs_install |= not matches
            if not matches:
                stale_packages.append(frontend / 'node_modules' / name)
    if specs and needs_install:
        if verify_only:
            raise ValueError('Installed components differ from reactor selection: ' + str(frontend))
        # npm may trust its hidden lock even when the installed bytes were replaced.
        # Remove only packages we just proved stale so npm must extract them again.
        for package in stale_packages:
            if package.is_symlink():
                package.unlink()
            elif package.exists():
                shutil.rmtree(package)
        print('Installing local reactor components for ' + str(frontend), flush=True)
        _npm_install_rule().install(
            lambda attempt: subprocess.run(attempt, cwd=frontend, check=True),
            ['npm', 'install', '--no-save', '--ignore-scripts', '--no-audit', '--no-fund', *specs],
            lambda message: print(message, flush=True))


def _npm_install_rule():
    """cedar-cli's rule for an npm install: once more if npm dropped an optional dependency.

    This script runs under the system Python, where the CLI's package is not importable, so the
    module is loaded from the cedar-cli checkout beside this repository, as the train loads the
    CLI's policies.
    """
    path = Path(__file__).resolve().parents[3] / 'cedar-cli' / 'org' / 'metadatacenter' / 'npm_install.py'
    spec = importlib.util.spec_from_file_location('cedar_cli_npm_install', path)
    if spec is None or spec.loader is None or not path.is_file():
        raise RuntimeError('cedar-cli npm install rule is missing: ' + str(path))
    rule = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rule)
    return rule


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] in ('sync', 'verify'):
        sync(Path(sys.argv[2]), Path(sys.argv[3]), verify_only=sys.argv[1] == 'verify')
    else:
        sys.exit(0 if current(Path(sys.argv[1]), Path(sys.argv[2])) else 1)

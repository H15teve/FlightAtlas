import importlib.util,json,pytest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PLUGIN=ROOT/'plugins/flight-atlas'

def load_installer():
    spec=importlib.util.spec_from_file_location('install_antigravity',ROOT/'scripts/install_antigravity.py')
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def test_antigravity_manifest():
    manifest=json.loads((PLUGIN/'plugin.json').read_text(encoding='utf-8'))
    assert isinstance(manifest.get('displayName'),str) and manifest['displayName'].strip()
    prompts=manifest.get('suggestedPrompts')
    assert isinstance(prompts,list) and len(prompts)==3 and all(isinstance(p,str) and p.strip() for p in prompts)
    logo=manifest.get('logo')
    assert isinstance(logo,str) and not Path(logo).is_absolute()
    assert (PLUGIN/logo).is_file()

def test_install_antigravity(tmp_path):
    installer=load_installer()
    target=tmp_path/'flight-atlas'
    rc=installer.main(['--target',str(target)])
    assert rc==0
    for rel in ['plugin.json','skills/flight-report/SKILL.md','skills/flight-video/SKILL.md','assets/logo.svg']:
        assert (target/rel).is_file(),rel
    assert not any(p.name=='__pycache__' for p in target.rglob('*'))
    rc2=installer.main(['--target',str(target)])
    assert rc2!=0

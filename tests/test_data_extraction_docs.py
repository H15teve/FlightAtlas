"""Packaged onboarding remains usable without the author's private notebook."""
import csv,hashlib,json,re
from pathlib import Path
from PIL import Image
from build import BASE

ROOT=BASE.parents[1]
REF=BASE/'skills/flight-report/references'

def test_user_tutorial_and_packaged_prompt_match_and_use_v3():
    prompt=(REF/'extraction-prompt.txt').read_text(encoding='utf-8').strip()
    tutorial=(BASE/'docs/data-extraction.md').read_text(encoding='utf-8')
    block=tutorial.split('<!-- extraction-prompt:start -->')[1].split('<!-- extraction-prompt:end -->')[0]
    embedded=block.split('```text\n')[1].rsplit('```',1)[0].strip()
    assert embedded==prompt
    assert prompt==(REF/'qianrang-v3/00-首次全量.txt').read_text('utf8').strip()
    assert "不要运行命令" in prompt and "Python" not in prompt
    assert [len(x.split("\t")) for x in prompt.splitlines() if x.startswith("行程项编号\t")]==[15,17]
    assert len(list((REF/'qianrang-v3').glob("*.txt")))==8

def test_onboarding_local_links_and_tutorial_assets():
    for document in [ROOT/'README.md',*sorted((BASE/'docs').glob('*.md')),REF/'data-extraction.md',REF/'first-run.md',REF/'input-and-options.md']:
        text=document.read_text(encoding='utf-8')
        targets=re.findall(r'\[[^\]]*\]\(([^)]+)\)',text)+re.findall(r'<img\b[^>]*src="([^"]+)"',text)
        for target in targets:
            if '://' in target or target.startswith('#'):continue
            assert (document.parent/target.split('#')[0]).resolve().is_file(),(document.name,target)
    folder=BASE/'assets/tutorial'
    proof=json.loads((folder/'provenance.json').read_text(encoding='utf-8'))
    assert not proof['originals_in_distribution'] and len(proof['assets'])==4
    for asset in proof['assets']:
        path=folder/asset['file']
        assert hashlib.sha256(path.read_bytes()).hexdigest()==asset['sha256']
        with Image.open(path) as image:assert image.width>=800 and image.height>=1000
    assert not list(folder.glob('*.jpg'))

"""Copy the FlightAtlas plugin into the Antigravity user plugin directory; never uploads."""
import argparse,json,shutil,sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SRC=ROOT/'plugins/flight-atlas'
DEFAULT_TARGET=Path.home()/'.gemini'/'config'/'plugins'/'flight-atlas'
IGNORED=shutil.ignore_patterns('__pycache__','node_modules','.pytest_cache','*.pyc')

def count_files(src):
    total=0
    for path in src.rglob('*'):
        if not path.is_file():continue
        parts=path.relative_to(src).parts
        if any(x in {'__pycache__','node_modules','.pytest_cache'} for x in parts):continue
        if path.suffix=='.pyc':continue
        total+=1
    return total

def install(target,force=False,dry_run=False,src=SRC):
    target=Path(target).expanduser()
    if target.exists() and not force:
        raise FileExistsError(f'Target already exists: {target}. Use --force to update.')
    files=count_files(src)
    if not dry_run:
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copytree(src,target,ignore=IGNORED,dirs_exist_ok=True)
    return {'target':str(target),'files':files,'dry_run':dry_run}

def main(argv=None):
    p=argparse.ArgumentParser(description='Install FlightAtlas plugin into Antigravity.')
    p.add_argument('--target',default=str(DEFAULT_TARGET))
    p.add_argument('--force',action='store_true')
    p.add_argument('--dry-run',action='store_true')
    a=p.parse_args(argv)
    try:
        result=install(a.target,force=a.force,dry_run=a.dry_run)
    except FileExistsError as exc:
        print(str(exc),file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False))
    return 0

if __name__=='__main__':
    raise SystemExit(main())

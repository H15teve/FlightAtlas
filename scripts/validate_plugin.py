"""Read-only manifest, paths, skill metadata and redistribution validation."""
import argparse,json,re,sys,urllib.request
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];PLUGIN=ROOT/'plugins/flight-atlas'
def validate(schema_path=None):
    portable=json.loads((PLUGIN/'plugin.json').read_text(encoding='utf-8'))
    if schema_path:
        import jsonschema
        jsonschema.validate(portable,json.loads(Path(schema_path).read_text(encoding='utf-8')))
    assert set(portable)<= {'$schema','name','version','description','author','homepage','repository','license','keywords','extensions','displayName','logo','suggestedPrompts'}
    assert portable['name']=='flight-atlas' and re.fullmatch(r'\d+\.\d+\.\d+',portable['version'])
    if 'displayName' in portable:
        assert isinstance(portable['displayName'],str) and portable['displayName'].strip()
    if 'logo' in portable:
        logo_rel=portable['logo']
        assert isinstance(logo_rel,str) and not Path(logo_rel).is_absolute() and Path(logo_rel).suffix.lower() in {'.svg','.png','.jpg','.jpeg','.webp'}
        logo_path=(PLUGIN/logo_rel).resolve()
        assert logo_path.is_relative_to(PLUGIN) and logo_path.is_file(),logo_rel
    if 'suggestedPrompts' in portable:
        prompts=portable['suggestedPrompts']
        assert isinstance(prompts,list) and 1<=len(prompts)<=3 and all(isinstance(x,str) and x.strip() for x in prompts)
    package=json.loads((PLUGIN/'package.json').read_text(encoding='utf-8'))
    lock=json.loads((PLUGIN/'package-lock.json').read_text(encoding='utf-8'))
    assert package['version']==lock['version']==lock['packages']['']['version']==portable['version']
    compatibility=json.loads((PLUGIN/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))
    assert compatibility['name']==portable['name'] and compatibility['version']==portable['version']
    skill=(PLUGIN/compatibility['skills']).resolve();assert skill.is_relative_to(PLUGIN) and skill.is_dir()
    import yaml
    for name in ['flight-report','flight-video']:
        text=(skill/name/'SKILL.md').read_text(encoding='utf-8')
        assert text.startswith('---\n')
        front=yaml.safe_load(text.split('---',2)[1])
        assert front['name']==name and 0<len(front['description'])<1024
        ui=yaml.safe_load((skill/name/'agents/openai.yaml').read_text(encoding='utf-8'))
        assert 25<=len(ui['interface']['short_description'])<=64 and '$'+name in ui['interface']['default_prompt']
        for ref in re.findall(r'\]\(([^)]+\.md)\)',text):
            target=(skill/name/ref).resolve()
            assert target.is_relative_to(PLUGIN) and target.is_file(),ref
    text=(skill/'flight-report/SKILL.md').read_text(encoding='utf-8')
    for file in ['scripts/generate_video.py','engine/video_plan.py','engine/video_scene.py','engine/video_reels.py','assets/data/video_roll.json','engine/video_stories.py','engine/video_globe.cpp','engine/weather.py','requirements-video.txt','assets/audio/default_bgm.ogg','assets/audio/LICENSE.md','assets/audio/provenance.json','assets/data/airport_events_2026.json','assets/data/airport_events_2027.json','assets/data/video_map_names.json','assets/data/video_cities.json','assets/data/video_alliance_updates.json','docs/video.md','skills/flight-video/references/logo-guide.md','skills/flight-video/references/annual-report-prompt.txt']:
        assert (PLUGIN/file).is_file(),file
    assert (PLUGIN / "engine/video_fonts.py").is_file()
    for family in ("orbitron", "spacegrotesk", "jetbrainsmono", "smiley"):
        name = "SmileySans-Oblique" if family == "smiley" else family
        folder = PLUGIN / "assets/fonts"
        assert (folder / (name + ".ttf")).is_file()
        assert "SIL OPEN FONT LICENSE" in (folder / (family + "-license.txt")).read_text("utf8").upper()
    marketplace=json.loads((ROOT/'.agents/plugins/marketplace.json').read_text(encoding='utf-8'))
    assert (ROOT/marketplace['plugins'][0]['source']['path']).resolve()==PLUGIN
    for match in re.findall(r'`(references/[^`]+\.md)`',text):assert (skill/'flight-report'/match).is_file()
    for name in ['LICENSE','ASSET_NOTICES.md','assets/data/pyecharts-assets-LICENSE','assets/round-flags/LICENSE.md']:
        assert (PLUGIN/name).is_file(),name
    print(json.dumps({'portable_manifest':'valid','codex_compatibility_paths':'valid','antigravity_manifest':'valid','skill_frontmatter':'valid','license_notices':'present','installed_in_codex':False}))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--schema');a=p.parse_args();validate(a.schema)

"""Exercise the real settings form through persistence and next startup."""
import json
from pathlib import Path
import yaml

from src.common.config import load_config
from src.common.skills import attack_bounds, selected_skill
from src.ui.live_config import LiveConfigStore
from src.ui.workspace_settings import WorkspaceSettings


def test_settings_saves_each_job_and_skill_and_switches_back(app, paths, tmp_path):
    root = tmp_path
    (root/'config').mkdir()
    default = yaml.safe_load((Path(__file__).parents[2]/'config/default.yaml').read_text(encoding='utf-8'))
    default['character'] = {'name':'test'}
    (root/'config/default.yaml').write_text(yaml.safe_dump(default), encoding='utf-8')
    directory = root/'data/templates/players/test'
    directory.mkdir(parents=True)
    for name in ('nametag.png', 'medal.png'):
        (directory/name).touch()
    rows = [dict(key='thunderbolt', skill_id=2201005, name='Thunder', job='法师（冰，雷）',
                 level=30, range={'lt':[-170,-70], 'rb':[170,70]}, mob_count=6),
            dict(key='ice', skill_id=2211002, name='Ice', job='巫师（冰，雷）',
                 level=30, range={'lt':[-200,-150], 'rb':[200,150]}, mob_count=6),
            dict(key='front', skill_id=1, name='Front', job='战士',
                 level=30, range={'lt':[-150,-70], 'rb':[-16,0]}, mob_count=3)]
    for row in rows:
        row['source_node'] = 'Skill/test/skill/'+str(row['skill_id'])+'/level/30'
    catalog = root/'.runtime/m7/skills/catalog.json'
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps(dict(version=1, skills=rows)), encoding='utf-8')
    running = load_config(root/'config')
    widget = WorkspaceSettings(paths, running, store=LiveConfigStore(root, startup=running))
    try:
        for row in [rows[1], rows[2], rows[0], rows[1]]:
            widget.job.setCurrentText(row['job'])
            widget.skill.setCurrentIndex(widget.skill.findData(row['key']))
            widget.save()
            assert not widget.dirty and widget.restart_pending, widget.message.text()
            reloaded = load_config(root/'config')
            assert reloaded['combat']['skill'] == row['key']
            assert reloaded['character']['job'] == row['job']
            actual = selected_skill(reloaded)
            assert actual['source_range'] == row['range']
            assert attack_bounds(actual, 'left') == (*row['range']['lt'], *row['range']['rb'])
            assert actual['mob_count'] == row['mob_count']
        assert running['combat']['skill'] == 'thunderbolt'
        assert running['skills']['thunderbolt']['range'] == default['skills']['thunderbolt']['range']
    finally:
        widget.close()

"""UI catalog metadata; extracted ranges can be used directly at runtime."""
from src.common.skills import valid_range
import json
from pathlib import Path


class SkillCatalog:
    def __init__(self,root):
        self.path=Path(root)/'.runtime/m7/skills/catalog.json'
        self.rows=[]
        self.reload()

    def reload(self):
        if not self.path.exists():return
        data=json.loads(self.path.read_text(encoding='utf-8'))
        if data.get('version')!=1 or not isinstance(data.get('skills'),list):raise ValueError('技能目录格式错误')
        self.rows=data['skills']

    def skill(self,key):return next((row for row in self.rows if row['key']==key),None)

    def jobs(self):
        return sorted({r['job'] for r in self.rows if valid_range(r.get('range'))})

    def skills(self,job):return [r for r in self.rows if r['job']==job and valid_range(r.get('range'))]

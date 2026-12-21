"""Apply source-checked AI corrections to a NEW draft, never attest human review."""
import argparse
import copy
import json
from pathlib import Path


def corrected(draft, corrections):
    result=copy.deepcopy(draft)
    for change in corrections:
        recipe=result['translations'][change['recipe_id']]
        if recipe['source_sha256']!=change['source_sha256']:
            raise ValueError('Recipe source changed: '+change['recipe_id'])
        for field,values in change['changes'].items():
            if field not in ('title','ingredients','instructions'):
                raise ValueError('Unsupported translation field')
            if recipe[field]!=values['before']:
                raise ValueError('Translation changed: '+change['recipe_id']+'/'+field)
            if isinstance(values['before'],list) and len(values['before'])!=len(values['after']):
                raise ValueError('Do not change the number of recipe lines')
            recipe[field]=values['after']
        recipe['reviewed_by']=''
        recipe['translated_by']+='; correction linguistique IA 2026-11-29, relecture humaine à effectuer'
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('draft','corrections','output'):parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args()
    result=corrected(json.loads(args.draft.read_text()),json.loads(args.corrections.read_text()))
    with args.output.open('x') as handle:json.dump(result,handle,ensure_ascii=False,indent=2)


if __name__=='__main__':main()

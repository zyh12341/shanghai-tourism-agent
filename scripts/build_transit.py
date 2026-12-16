"""Index the user's Dify export by literal route number and ordered stops."""
import json
import re
import sys
from pathlib import Path
from core.config import ROOT


def build(text):
    buses, metro = {}, []
    for block in text.split('\n\n'):
        url = re.search(r'来源：(https://[^｜\s]+)', block)
        if not url:
            continue
        head = block.split('\n')[0]
        match = re.match(r'T\d+｜([^（(｜]+路)[(（]',head)
        if match and '｜站点顺序' in head and '完整站序' in block:
            buses.setdefault(match[1], []).append([block,url[1]])
        stops = re.search(r'全线方向站序为：([^。\n]+)',block)
        if '｜地铁' in head and stops:
            metro.append([stops[1].split('、'),block,url[1]])
    return {'buses':buses,'metro':metro}


if __name__=='__main__':
    data=build(Path(sys.argv[1]).read_text('utf-8-sig'))
    if not data['buses'] or not data['metro']:
        raise ValueError('Expected Shanghai transport detail export')
    path=ROOT/'.cache/transit.json'
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data,ensure_ascii=False),'utf8')
    print(len(data['buses']),len(data['metro']))

"""Match names in local guide and dining records, never infer walking distances."""
import re

# Search aliases only. An area name is not proof of proximity or transit time.
AREAS = ('外滩','豫园','南京路','陆家嘴','静安寺','田子坊','新天地','人民广场',
         '迪士尼','武康路','徐家汇','朱家角','淮海中路','中山公园','世纪公园',
         '武康大楼','安福路','龙华','西岸','衡山路','肇嘉浜路','美罗城','五角场','大学路','北外滩','七宝','滴水湖','虹桥天地','中华艺术宫')


def areas(text):
    normalized = re.sub(r'南京[东西]路', '南京路', re.sub(r'来源：[^\n]*', '', text))
    without_north = normalized.replace('北外滩', '')
    return [a for a in AREAS if a in (normalized if a == '北外滩' else without_north)]


def route_focus(plan, groups):
    days = plan.constraints.duration_days
    cats = {c for q in plan.retrieval_queries for c in q.categories}
    if not days or not {'guides','dining'} <= cats:
        return []
    guides = [s.content for group in groups for s in group if any(b.category == 'guides' for b in s.bindings)]
    names = areas('\n'.join(guides))
    names.sort(key=lambda a: not any(a in entity for entity in plan.entities))
    if not names:
        for guide in guides:
            for row in re.findall(r'第\s*\d+\s*天[：:]([^\n]+)', guide):
                stop = row.split('→')[-1].strip()
                if re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9·]{2,21}', stop) and stop not in names:
                    names.append(stop)
    return names[:min(days, 4)]


def matches_area(content, name):
    return name in areas(content) if name in AREAS else name in content


def area_links(sources):
    guides = [s for s in sources if any(b.category=='guides' for b in s.bindings)]
    meals = [s for s in sources if any(b.category=='dining' for b in s.bindings)]
    return [{'area': a, 'guide_ids': [s.id for s in guides if a in areas(s.content)],
             'meal_ids': [s.id for s in meals if a in areas(s.content)]}
            for a in areas('\n'.join(s.content for s in guides))
            if any(a in areas(s.content) for s in meals)]



def recommendation_links(specs, entities, sources):
    """Surface direct relationships for open suggestions, never infer distances."""
    import re
    if len(specs)!=1 or specs[0].type not in ('itinerary','attraction'):
        return {}
    task = specs[0]
    links = {}
    for place in entities:
        if len(place)<2 or place in ('上海','上海市','中国'):
            continue
        for source in sources:
            if not any(b.task_id==task.id for b in source.bindings):
                continue
            body = source.content.split('来源：')[0]
            for line in body.splitlines():
                if place not in line:
                    continue
                if '→' in line or ('依次经过' in line and '线路' in line):
                    links[source.id] = '同线路点位，不能推断距离'
                elif re.search(r'毗邻|紧邻|相邻|旁边|对面|附近|步行可达|周边',line):
                    links[source.id] = '文中含位置关系，请核实对象'
    return links

"""Check combined day plans before exposing each day to the visitor."""
import re
from core.retrieval_context import task_specs
from tools.route_context import area_links, areas


def daily_tasks(plan, query):
    days = plan.constraints.duration_days
    if not days or not re.search(r'每天|每日|每晚|每一[天晚]|逐日|每个晚上|daily|each (?:day|night)|every (?:day|night)|per (?:day|night)', query, re.I):
        return {}
    if re.search(r'多套|多种|[两二三\d]套|[两二三\d]个方案|alternatives|multiple plans', query, re.I):
        return {}
    groups = {key: {t.id for t in task_specs(plan) if key in t.categories}
              for key in ('guides', 'hotels', 'dining')}
    return groups if all(groups.values()) else {}


def daily_error(text, day, groups, tasks, ids, outcome, lang):
    if not groups:
        return
    heading = rf'第\s*{day}\s*天' if lang == 'zh' else rf'Day\s+{day}\b'
    if not re.match(heading, text, re.I):
        return 'wrong_day_sequence'
    if any(not group & tasks for group in groups.values()):
        return 'missing_daily_task'
    meal = re.search(r'(?im)^(?:吃|用餐|Eat|Food)[：:]\s*(.+)', text)
    stay = re.search(r'(?im)^(?:住|住宿|Stay)[：:]\s*(.+)', text)
    if not meal or not stay or not text[:meal.start()].strip()[len(re.match(heading,text,re.I)[0]):].strip():
        return 'missing_daily_detail'
    links = area_links(outcome.sources)
    itinerary = text[:meal.start()]
    if links and lang == 'zh' and areas(itinerary):
        if not any(link['area'] in areas(itinerary) and ids.intersection(link['meal_ids'])
                   and ids.intersection(link['guide_ids']) for link in links):
            return 'unmatched_daily_meal'
    for key, line in [('hotels', stay[1]), ('dining', meal[1])]:
        allowed = set().union(*(outcome.support[t] for t in groups[key] & tasks))
        evidence = '\n'.join(s.content for s in outcome.sources if s.id in allowed & ids)
        if not evidence or not re.sub(r'\[S\d+\]', '', line).strip():
            return 'missing_daily_evidence'
        if key == 'hotels':
            numbers = re.findall(r'\d+', re.sub(r'\[S\d+\]', '', line))
            if not numbers or not set(numbers) <= set(re.findall(r'\d+', evidence)):
                return 'unverified_stay_address'
        if lang == 'zh':
            # Require the street and building together, not just a number somewhere.
            streets = re.findall(r'[\u4e00-\u9fff]{1,2}(?:路|街|道|弄)\d+(?:号|弄)', line)
            if key == 'hotels' and '号' in evidence and not streets and '号' not in line:
                return 'missing_street_number'
            if any(street not in evidence.replace(' ', '') for street in streets):
                return 'unsupported_street_number'


def food_walk(plan):
    if not 1 <= (plan.constraints.duration_days or 0) <= 7 or len(plan.tasks)!=2:
        return False
    return (any(t.type in ('attraction','itinerary') for t in plan.tasks)
            and any(t.type=='dining' for t in plan.tasks)
            and any(re.search(r'附近|周边|景区|景点',t.query_zh) for t in plan.tasks if t.type=='dining'))

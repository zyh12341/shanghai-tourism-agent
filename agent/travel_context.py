"""Resolve short travel refinements only from previous user text."""
import re

from intent_rag.grounding import NUMBERS
from intent_rag.schemas import IntentTask

N = r'(?:\d{1,2}|[一二两三四五六七八九十]|one|two|three|four|five|six|seven|eight|nine|ten)'
RANGE = re.compile(rf'(?<!\d)({N})\s*(?:天|days?)?\s*(?:[-~–—～至到或]|or|to)\s*({N})[\s-]*(?:天|日游|days?\b)',re.I)
FOOD = re.compile(r'附近.{0,8}好吃的|好吃的|美食|餐饮|餐厅|restaurants?|food|where to eat',re.I)
DISTRICT = re.compile(r'(?:徐汇|黄浦|浦东新|静安|长宁|普陀|虹口|杨浦|闵行|宝山|嘉定|金山|松江|青浦|奉贤|崇明)区|Xuhui\b',re.I)


def day_range(query):
    m = RANGE.search(query)
    if not m:
        return None
    lo, hi = [int(n) if n.isdigit() else NUMBERS[n.lower()] for n in m.groups()]
    if 1 <= lo < hi <= 30:
        return lo, hi, m.group()


def refinement(query, history):
    if len(query)>90 or not re.search(r'天左右|天吧|打卡|出名|著名|改成|换成|那就|^\s*\d+\s*天|days?\b|famous|iconic',query,re.I):
        return ''
    if re.search(r'换个话题|重新规划|只要|只看|不用|不要|不吃|不考虑|不需要|取消|instead|only|without|forget|no food',query,re.I):
        return ''
    previous = next((m['content'] for m in reversed(history) if m['role']=='user'), '')
    if not re.search(r'游|玩|景点|景区|行程|trip|visit|sights?',previous,re.I):
        return ''
    if DISTRICT.search(query) or re.search(r'去.{1,8}(?:市|区|玩)|北京|广州|杭州|苏州|南京市',query):
        return ''
    return previous


def reconcile(result, query, previous):
    if result.intent=='invalid' or result.out_of_scope_requests:
        return
    span = day_range(query)
    if span and result.tasks:
        lo, hi, phrase = span
        # The upper bound is the planning horizon, not a fixed commitment.
        result.constraints.duration_days = hi
        result.constraint_evidence['duration_days'] = phrase
        result.constraints.additional['day_range'] = phrase
        result.constraint_evidence.setdefault('additional',phrase)
    if not previous or not any(t.type in ('itinerary','attraction') for t in result.tasks):
        return
    food = FOOD.search(previous)
    district = DISTRICT.search(previous)
    if not district or not food or re.search(r'不吃|不要|不用|无需|不考虑|without|no food',previous,re.I):
        return
    place = district.group()
    label = '徐汇区' if place.lower()=='xuhui' else place
    if any(DISTRICT.search(t.query_zh) and label not in t.query_zh for t in result.tasks):
        return
    if not any(label in t.query_zh for t in result.tasks):
        return
    if not any('dining' in t.categories for t in result.tasks) and len(result.tasks)<6:
        result.tasks.append(IntentTask(type='dining',query_zh=label+'景点周边特色餐厅' if '附近' in previous else label+'特色餐厅',
                                       categories=['dining'],request_evidence=[food.group()]))
        result.intent='multi_mix'


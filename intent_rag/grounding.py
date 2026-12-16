"""Keep time expressions at the precision actually supplied by the user."""
import re

NUMBERS={'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10,
         '半':.5,'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10,'half':.5}
TOKEN=r'\d+(?:\.\d+)?|[一二两三四五六七八九十半]+|one|two|three|four|five|six|seven|eight|nine|ten|half'


def quantity(text,units):
    if units.startswith('天') and re.fullmatch(r'(?:for\s+)?a\s+day',text.strip(),re.I):
        return 1.0
    match=re.search('('+TOKEN+r')[\s-]*(?:'+units+')',text,re.I)
    if not match:return None
    value=match.group(1).lower()
    if value in NUMBERS:return NUMBERS[value]
    try:return float(value)
    except ValueError:return None


def preserve_time_precision(constraints,evidence,context):
    changes=[]
    for field,units in [('duration_days',r'天|日|days?\b'),('duration_hours',r'小时|钟头|hours?\b|hrs?\b')]:
        current=getattr(constraints,field)
        if current is None:continue
        quote=evidence.get(field,'')
        explicit=quantity(quote,units) if quote and quote in context else None
        if explicit is None or abs(explicit-current)>1e-6:
            setattr(constraints,field,None);evidence.pop(field,None)
            if quote and quote in context:
                constraints.additional['duration_text']=quote
                evidence['additional']=context
            changes.append('preserved_raw_time_instead_of_inferred_'+field)
    if constraints.travel_time is None:
        temporal=re.search(r'day after tomorrow|this weekend|tomorrow|today|后天|明天|今天|这个周末|这周末|本周末',context,re.I)
        if temporal:
            constraints.travel_time=temporal.group();evidence['travel_time']=temporal.group();changes.append('retained_explicit_relative_date')
    return changes

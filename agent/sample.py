"""Three curated route excerpts for local demos without a dataset service."""
import re

from core.retrieval_context import task_specs
from core.schemas import Citation, Evidence, EvidenceBinding

CITY = "https://www.shanghai.gov.cn/nw17239/"
EN_TITLES = {"杨浦": "Two days in Yangpu", "金山": "Jinshan with kids", "浦东": "A park walk in Pudong"}
ROUTES = [
    ("杨浦 · 两日漫游", "杨浦|复兴岛|巧克力|yangpu|fuxing|chocolate",
     "第一天，从复兴岛公园出发，到珍得巧克力剧场，再去上海国际时尚中心、敦煌当代美术馆、长阳创谷，最后到秦皇岛路游船码头。\n\n第二天，从中国近现代新闻出版博物馆出发，经过荣庆堂、大学路步行街和江湾体育场，到杨浦区文化艺术中心。两天共 11 站，想走得轻松些可以减少停靠点。",
     "Day 1 · Start at Fuxing Island Park, then visit the chocolate theatre, Shanghai International Fashion Center, Dunhuang Contemporary Art Museum and Changyang Campus. Finish at Qinhuangdao Road Wharf.\n\nDay 2 · Visit the China Modern Press and Publication Museum, Rongqingtang, Daxue Road and Jiangwan Stadium. Finish at Yangpu Culture and Arts Center. With 11 stops across two days, consider skipping a few for a slower pace.",
     "20250430/a3efe384da7544e38e8a74c10714f73b.html"),
    ("金山 · 金彩童行拾趣游", "金山|亲子|带娃|孩子|jinshan|kids|children|family",
     "金山这条线路从廊下郊野公园出发，接着去吕巷水果公园、山阳田园，最后到金山城市沙滩的阿浪欢乐世界。\n\n带孩子出行可以先选一两站，给休息留些时间。出发前请确认当天开放情况。",
     "In Jinshan, start at Langxia Country Park, then continue to Lüxiang Fruit Park, Shanyang Countryside and the amusement area at Jinshan City Beach.\n\nWith children, consider choosing one or two stops and leaving time for breaks. Check opening arrangements before you go.",
     "20250430/a3efe384da7544e38e8a74c10714f73b.html"),
    ("浦东 · 森野治愈漫步", "浦东|沿北|汤巷|横沔|沔青|pudong|citywalk",
     "浦东这条步行线依次串起沿北公园、汤巷公园、横沔公园和沔青公园，全程约 8 公里。\n\n想少走一点，可以只选前两座公园。这个建议只按路线顺序安排，沿途通行情况请以现场为准。",
     "The Pudong walk connects Yanbei, Tangxiang, Hengmian and Mianqing parks in that order. The full route is about 8 km.\n\nFor a shorter walk, try just the first two parks. Check local access before setting out.",
     "20260824/e9181866a5304f4485d3b0ea18981e1d.html"),
]


def match(query):
    return next((row for row in ROUTES if re.search(row[1], query, re.I)), None)


def source(row, number, bindings):
    return Evidence(id=f"S{number}", content=row[0]+"\n"+row[2], bindings=bindings,
                    citations=[Citation(dataset_id="local_sample", document=row[0], url=CITY+row[4])])


class SampleRetriever:
    async def close(self):
        pass

    async def retrieve(self, plan):
        groups = {}
        for task in task_specs(plan):
            row = match(task.query_zh)
            if not row:
                continue
            for category in task.categories:
                if category in ("guides", "attractions"):
                    groups.setdefault(row, []).append(EvidenceBinding(
                        task_id=task.id, query_zh=task.query_zh, category=category, dataset_id="local_sample"))
        return [source(row, i, bindings) for i, (row, bindings) in enumerate(groups.items(), 1)], ["local_sample"]


class DemoAgent:
    """Offline route reader. No claims of semantic classification or generation."""
    index = None

    async def start(self):
        pass

    async def close(self):
        pass

    async def events(self, request, history):
        q = request.query
        en = request.output_language == "en" if request.output_language else not re.search("[一-鿿]", q)
        row = match(q)
        if not row and re.search("这条|这段|那条|this route|that walk", q, re.I):
            row = next((match(m["content"]) for m in reversed(history)
                        if m["role"] == "user" and match(m["content"])), None)
        yield "status", {"stage": "retrieve_chinese_queries"}
        sources = [source(row, 1, []).model_dump()] if row else []
        if row:
            answer = ("Route excerpt · " + EN_TITLES[row[0][:2]] if en else "线路节选 · " + row[0]) + " [S1]\n\n" + row[3 if en else 2]
        else:
            answer = ("Choose a sample route in Yangpu, Jinshan or Pudong." if en else
                      "离线演示只收录了三条路线。可以试试杨浦两日游、金山亲子游或浦东公园漫步。")
        yield "sources", {"sources": sources}
        yield "delta", {"text": answer}
        yield "final", {"mode": "demo", "answer": answer, "sources": sources, "original_query": q}


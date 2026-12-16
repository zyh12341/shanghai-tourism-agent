import asyncio

from fastapi.testclient import TestClient

from agent.sample import SampleRetriever
from core.config import Settings
from core.schemas import QueryPlan, RetrievalQuery, Constraints
from main import create_app


def test_demo_session_isolation_and_sources():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        def ask(text, session="one", language="zh"):
            return client.post("/api/chat", json={"query": text, "session_id": session,
                                                  "output_language": language}).json()["data"]

        result = ask("浦东公园漫步")
        assert result["sources"][0]["citations"][0]["url"].startswith("https://www.shanghai.gov.cn/")
        assert "8 km" in ask("这条路线呢", language="en")["answer"]
        assert not ask("这条路线呢", "two")["sources"]
        assert not ask("预订外地酒店")["sources"]


def test_sample_does_not_bind_route_evidence_to_hotel_requests():
    plan = QueryPlan(constraints=Constraints(), retrieval_queries=[
        RetrievalQuery(query_zh="杨浦游览路线", categories=["guides"]),
        RetrievalQuery(query_zh="杨浦酒店", categories=["hotels"])])
    sources, warnings = asyncio.run(SampleRetriever().retrieve(plan))
    assert [b.task_id for b in sources[0].bindings] == ["task_1"]
    assert "local_sample" in warnings
    agent = create_app(Settings(sample_routes=True, classifier_mode="llm")).state.agent
    assert agent.answer_service.origin == "local_sample"
    asyncio.run(agent.close())


def test_heritage_route(monkeypatch):
    monkeypatch.setenv("DIFY_DATASET_HERITAGE", "heritage-fixture")
    query = RetrievalQuery(query_zh="上海绒绣", categories=["heritage"])
    assert Settings.load().datasets[query.categories[0]] == "heritage-fixture"


def test_bilingual_ui_and_explicit_language():
    with TestClient(create_app(Settings(mode="demo"))) as client:
        page = client.get("/").text
        assert "上海漫游" in page and 'id="locale"' in page
        data = client.post("/api/chat", json={"query": "杨浦两日游", "output_language": "en"}).json()["data"]
        assert "Two days in Yangpu" in data["answer"]

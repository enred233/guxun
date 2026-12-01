import json

import pytest
from stocknews_scoring import RawNews, Scorer
from stocknews_scoring.heuristic import EntityMatcher
from stocknews_scoring.prompts import build_prompt

from app.event_cluster import normalize_title
from app.flash_titles import clean_summary, split_flash_title
from app.news_store import NewsStore
from app.timeutil import utc_now


# Excerpts from the November 25 flash feeds, including their original headline boundaries.
@pytest.mark.parametrize(("headline", "body", "summary"), [
    ("博雅生物：公司静注人免疫球蛋白先后获得巴基斯坦、多米尼加的产品注册证书",
     "有投资者向博雅生物（300294.SZ）提问，公司和Aisapak在巴基斯坦投资2.35亿美元血浆制品合作项目出资比例是怎么分配的？", ""),
    ("联想刘军：AI PC将成为算力基础设施重要组成部分",
     "11月24日，联想中国举行FY2026/2027财年上半年总结会。会上披露，联想AI PC累计销量突破700万台，AI PC在消费PC销售额中的占比突破60%。",
     "联想中国举行半财年总结会。"),
    ("美国钢铁价格达到四年来新高 亚洲钢铁无视关税大量涌入美国",
     "由于数据中心建设需求大量的钢铁，美国国内钢铁价格已经达到四年来的最高水平，这也迫使买家转向来自亚洲的钢铁供应。", ""),
])
def test_card_and_model_receive_their_respective_flash_text(db, headline, body, summary):
    original = f"【{headline}】{body}"
    item = RawNews("flash", original, summary, "新浪全球快讯", utc_now())
    store = NewsStore(db)
    assert store.add_many([item, item]) == (1, 1)
    pending, = store.unscored()
    assert pending.title == headline
    assert body in pending.summary and summary in pending.summary
    result, = Scorer(llm="heuristic").score_batch([pending])
    assert store.save_score(result, source_item=pending)
    card = store.get_news("flash")
    assert card["title_original"] == original and card["summary"] == (summary or body)
    assert "【" not in card["title"] and body not in card["title"]


def test_migration_preserves_score_cluster_and_full_prompt(db):
    headline = "联想刘军：AI PC将成为算力基础设施重要组成部分"
    original = f"【{headline}】" + "财年总结会披露了销售数据。" * 40 + "天禧AI在下半财年将升级到5.0版本。"
    item = RawNews("legacy", original, original, "新浪全球快讯", utc_now())
    store = NewsStore(db)
    store.add_many([item])
    result, = Scorer(llm="heuristic").score_batch([item])
    store.save_score(result)
    with db.connect() as conn:
        conn.execute("UPDATE news SET title=?,title_original=NULL,title_norm=?,summary=?,dup_count=2",
                     (original[:500], normalize_title(original[:500]), original))
        conn.execute("DELETE FROM meta WHERE key='news_flash_titles_r9'")
        prior = dict(conn.execute("SELECT * FROM news").fetchone())
    db.init()
    db.init()
    with db.connect() as conn:
        row = dict(conn.execute("SELECT * FROM news").fetchone())
    assert db.get_meta("news_flash_titles_r9") == "1"
    assert (row["title"], row["title_zh"], row["title_original"]) == (headline, headline, original)
    assert prior["row_valid"] is None and row["row_valid"] == 1
    for key in prior.keys() - {"title", "summary", "title_original", "title_zh", "row_valid"}:
        assert row[key] == prior[key]
    raw = store.raw_from_row(row)
    prompt = build_prompt([raw], [], associations={raw.id: EntityMatcher([]).associate(raw)})
    sent, = json.loads(prompt.rsplit("\n", 1)[1])["news"]
    assert sent["title"] == headline and sent["summary"] == original.split("】", 1)[1]


@pytest.mark.parametrize(("title", "expected"), [
    ("【短标题】" + "文" * 30, None), ("【短标题】" + "文" * 31, "短标题"),
    ("【" + "题" * 58 + "】", None), ("【" + "题" * 59 + "】", "题" * 59),
    ("首句。" + "文" * 77, None), ("首句；" + "文" * 78, "首句"),
    ("问句？" + "文" * 100, "问句"), ("首句！" + "文" * 100, "首句"),
    ("文" * 101 + "。", "文" * 100 + "…"),
])
def test_flash_boundaries(title, expected):
    short, body = split_flash_title(title, "")
    assert short == (expected or title)
    if expected and not title.startswith("【"):
        assert body == title


@pytest.mark.parametrize(("source", "title", "prefix"), [
    ("财联社电报", "理想汽车26年三季度财报公布营收同比环比双增长",
     "【理想汽车26年三季度财报公布 营收同比环比双增长】财联社11月25日电，"),
    ("新浪全球快讯", "公司公布面向海外市场的新产品计划", "公司公布了面向海外市场的新产品计划。新浪财经讯 "),
    ("东方财富全球快讯", "公司调整产品交付时间", "公司调整产品交付时间。东方财富网11月25日讯，"),
    ("智通财经", "公司调整产品交付时间", "智通财经APP获悉，"),
    ("格隆汇", "公司调整产品交付时间", "格隆汇11月25日｜"),
])
def test_store_and_migration_keep_original_summary_for_scoring(db, source, title, prefix):
    body = "首批产品预计于下季度交付。"
    summary = prefix + body
    store = NewsStore(db)
    store.add_many([RawNews("item", title, summary, source, utc_now())])
    pending, = store.unscored()
    assert pending.summary == summary
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
        assert (row["summary"], row["title_original"]) == (body, None)
        conn.execute("UPDATE news SET summary=?,summary_original=NULL", (summary,))
        conn.execute("DELETE FROM meta WHERE key='news_summaries_r11'")
    db.init()
    db.init()
    assert db.get_meta("news_summaries_r11") == "1"
    assert store.unscored() == [pending]
    result, = Scorer(llm="heuristic").score_batch([pending])
    store.save_score(result, source_item=pending)
    card = store.get_news("item")
    assert (card["summary"], card["title_original"]) == (body, None)


@pytest.mark.parametrize(("title", "summary"), [
    ("公司预计年度净利润同比增长15%", "【公司预计年度净利润同比增长1.5%】新数据。"),
    ("该公司已经取得相关部门的经营许可", "【该公司尚未取得相关部门的经营许可】新数据。"),
    ("公司将召开临时股东大会", "【独家】公司将召开临时股东大会。"),
    ("市场动态", "格隆汇发布研究报告。消息来自财联社11月25日电。"),
    ("市场动态", "财联社电报报道了这笔交易。"),
])
def test_summary_preserves_distinct_headlines_and_attributions(title, summary):
    assert clean_summary(title, summary) == summary


def test_legacy_unsplit_title_keeps_full_bulletin_body():
    title = "【公司发布财报】财联社11月25日电，公司公布三季报。下季度的交付计划也已公布。"
    assert clean_summary(title, title) == "公司公布三季报。下季度的交付计划也已公布。"


@pytest.mark.parametrize(("first", "second"), [("一期", "二期"), ("第1期", "第2期"), ("I期", "II期")])
def test_project_phase_survives_ingestion_and_repair(db, first, second):
    title = f"公司董事会决定于明年正式启动海外生产基地{first}建设项目"
    original = title.replace(first, second) + "。详见公告。"
    store = NewsStore(db)
    store.add_many([RawNews("project", title, original, "财联社电报", utc_now())])
    with db.connect() as conn:
        assert conn.execute("SELECT summary FROM news").fetchone()[0] == original
        conn.execute("UPDATE news SET summary='详见公告。',summary_original=?", (original,))
        conn.execute("DELETE FROM meta WHERE key='news_summaries_r15'")
    db.init()
    db.init()
    assert db.get_meta("news_summaries_r15") == "1"
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
        assert row["summary_original"] == row["summary"] == store.raw_from_row(row).summary == original


def test_legacy_cluster_repair_preserves_appended_details_and_scoring_copy(db):
    title = "公司董事会决定于明年正式启动海外生产基地一期建设项目"
    original = title.replace("一期", "二期") + "。详见公告。"
    detail = "补充报道：二期投资额为9亿元。"
    store = NewsStore(db)
    store.add_many([RawNews("cluster", title, original, "财联社电报", utc_now())])
    with db.connect() as conn:
        conn.execute("ALTER TABLE news DROP COLUMN cluster_scoring_summary")
        conn.execute("UPDATE news SET dup_count=1,summary=?,summary_original=?", ("详见公告。\n" + detail, original))
        conn.execute("DELETE FROM meta WHERE key='news_summaries_r15'")
    db.init()
    db.init()
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM news").fetchone()
        assert row["summary_original"] == original
        assert row["summary"] == row["cluster_scoring_summary"] == original + "\n" + detail
        assert detail in store.raw_from_row(row).summary

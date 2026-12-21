# -*- coding: utf-8 -*-
"""UO-5：业务域 curator（分类审核员）+ 页面型知识对象（知识条目 + 可选术语链接）。

契约：
- 域 = 既有 knowledge category（R6 单一事实源，不造第二套域体系）；分类注册表
  v69 增审核员映射，admin 经分类管理面指派 category 级 reviewer；
- 审核员在**本租户**内可审批自己所审分类的公共库提交（列表只回本分类、审批
  越分类/越租户拒绝），普通用户行为不变（仍 403/404）；
- 页面 = 既有知识条目 + 可选 `linked_term_ids`（本体术语链接，写入时按租户校验
  存在、去重、拒绝未知）；不建第二知识库；
- `GET /{knowledge_id}/page` 返回页面契约：条目 + `page_state`（draft /
  pending_review / published / archived，从既有 visibility/submission/lifecycle
  派生，不另存状态）+ `domain`（分类元数据与审核员）+ 解析后的 `linked_terms`
  + 既有版本/修订计数（不丢版本治理）。
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as knowledge_auth
from neurova.api.endpoints import (
    knowledge as knowledge_module,
    knowledge_categories_api,
    notifications as notif_module,
)
from neurova.knowledge.categories_registry import CategoryRegistry
from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.term_registry import OntologyTermRegistry
from neurova.knowledge.repository import KnowledgeRepository
from tests.unit.api._realAccountFixture import seedAccounts

PREFIX = "/v1/knowledge"

ALICE = {"user_id": "u-alice", "username": "alice", "role": "user",
         "neuser_id": "u-alice", "tenant_id": "default"}
BOB = {"user_id": "u-bob", "username": "bob", "role": "user",
       "neuser_id": "u-bob", "tenant_id": "default"}
REV1 = {"user_id": "u-rev1", "username": "reviewer1", "role": "user",
        "neuser_id": "u-rev1", "tenant_id": "default"}
REV2 = {"user_id": "u-rev2", "username": "reviewer2", "role": "user",
        "neuser_id": "u-rev2", "tenant_id": "default"}
ADMIN = {"user_id": "u-admin", "username": "admin", "role": "admin",
         "neuser_id": "u-admin", "tenant_id": "default"}
UNRESTRICTED = {"restricted": False, "allowed_categories": [],
                "tenant_id": "default", "group_id": None,
                "default_category": None}


def _storePath(tmp_path):
    return str(tmp_path / "kb" / "knowledge_facts.db")


def _seedDomain(tmp_path):
    repo = KnowledgeRepository(str(tmp_path / "kb"))
    store = KnowledgeFactStore(_storePath(tmp_path))
    registry = CategoryRegistry(store)
    registry.create("finance", "财务知识", reviewerIds=["u-rev1"], actor="admin")
    registry.create("hr", "人事知识", reviewerIds=["u-rev2"], actor="admin")
    terms = OntologyTermRegistry(store)
    terms.register("OrderStatus", "relation", label="订单状态",
                   definition="订单流转状态", tenantId="default")
    terms.register("OrphanMetric", "concept", label="孤儿指标", tenantId="default")
    return repo, store, registry, terms


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "neurova.auth.user_group_model.resolveUserDepartment",
        lambda username, **kw: dict(UNRESTRICTED),
    )
    repo, store, registry, terms = _seedDomain(tmp_path)
    yield repo, store, registry, terms
    store.close()


def _create(repo, title, *, category="finance", owner=ALICE, **extra):
    return repo.create_knowledge(
        agent_id="a1", title=title, content="正文 " + title, category=category,
        owner_user_id=owner["user_id"], tenant_id=owner.get("tenant_id", "default"),
        **extra,
    )


class TestCategoryReviewerRegistry:
    def testMigrationV69CreatesReviewerTable(self, env):
        _repo, store, _registry, _terms = env
        assert int(store._conn.execute("PRAGMA user_version").fetchone()[0]) == 69
        names = {r[0] for r in store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        assert "knowledge_category_reviewers" in names

    def testReviewersRoundTripUpdateAndDelete(self, env):
        _repo, _store, registry, _terms = env
        finance = registry.get("finance")
        assert finance["reviewer_ids"] == ["u-rev1"]
        assert registry.categoriesReviewedBy("u-rev1") == ["finance"]

        updated = registry.update(categoryId="finance", reviewerIds=["u-rev2", "u-rev1"],
                                  actor="admin")
        assert updated["reviewer_ids"] == ["u-rev1", "u-rev2"]
        listed = {c["category_id"]: c for c in registry.list()}
        assert listed["finance"]["reviewer_ids"] == ["u-rev1", "u-rev2"]
        assert registry.reviewers("finance") == ["u-rev1", "u-rev2"]

        registry.update(categoryId="finance", reviewerIds=["u-rev2"], actor="admin")
        assert registry.categoriesReviewedBy("u-rev1") == []
        assert registry.categoriesReviewedBy("u-rev2") == ["finance", "hr"]

        assert registry.delete("finance") is True
        assert registry.reviewers("finance") == []
        assert registry.categoriesReviewedBy("u-rev2") == ["hr"]


class TestDomainCuratorReview:
    def testReviewerApprovesOnlyOwnCategorySubmissions(self, env):
        repo, _store, _registry, _terms = env
        financeId = _create(repo, "财务待审")["knowledge_id"]
        hrId = _create(repo, "人事待审", category="hr")["knowledge_id"]
        repo.submit_to_public(ALICE, financeId)
        repo.submit_to_public(ALICE, hrId)

        assert [p["knowledge_id"] for p in repo.pending_submissions(user=REV1)] == [financeId]
        assert [p["knowledge_id"] for p in repo.pending_submissions(user=REV2)] == [hrId]
        assert repo.pending_submissions(user=BOB) == []
        assert len(repo.pending_submissions(tenantId="default")) == 2

        # 越分类审批 → 拒绝；普通用户 → 拒绝
        with pytest.raises(PermissionError):
            repo.review_public_submission(REV2, financeId, approve=True)
        with pytest.raises(PermissionError):
            repo.review_public_submission(BOB, financeId, approve=True)

        approved = repo.review_public_submission(REV1, financeId, approve=True,
                                                note="域审核通过")
        assert approved["visibility"] == "public"
        assert approved["submission"]["status"] == "approved"
        assert approved["submission"]["reviewed_by"] == "u-rev1"

        # 管理员既有通道不变
        hrApproved = repo.review_public_submission(ADMIN, hrId, approve=True)
        assert hrApproved["visibility"] == "public"

    def testCrossTenantReviewerAndAdminCannotReview(self, env):
        repo, _store, _registry, _terms = env
        kid = _create(repo, "跨租户待审")["knowledge_id"]
        repo.submit_to_public(ALICE, kid)

        otherReviewer = dict(REV1, tenant_id="other")
        otherAdmin = dict(ADMIN, tenant_id="other")
        assert repo.canReview(otherReviewer, repo.find_item(kid)[1]) is False
        assert repo.canReview(otherAdmin, repo.find_item(kid)[1]) is False
        with pytest.raises(PermissionError):
            repo.review_public_submission(otherReviewer, kid, approve=True)
        with pytest.raises(PermissionError):
            repo.review_public_submission(otherAdmin, kid, approve=True)

    def testDepartmentWhitelistStillBlocksReviewer(self, env, monkeypatch):
        repo, _store, _registry, _terms = env
        kid = _create(repo, "白名单外待审")["knowledge_id"]
        repo.submit_to_public(ALICE, kid)
        monkeypatch.setattr(
            "neurova.auth.user_group_model.resolveUserDepartment",
            lambda username, **kw: (
                {"restricted": True, "allowed_categories": ["hr"],
                 "tenant_id": "default", "group_id": "g1",
                 "default_category": None}
                if username == "reviewer1" else dict(UNRESTRICTED)
            ),
        )
        assert repo.canReview(REV1, repo.find_item(kid)[1]) is False
        with pytest.raises(PermissionError):
            repo.review_public_submission(REV1, kid, approve=True)


class TestPageObject:
    def testCreateStoresValidatedTermLinks(self, env):
        repo, _store, _registry, _terms = env
        item = _create(repo, "订单页面", linked_term_ids=["OrderStatus", "OrderStatus"])
        assert item["linked_term_ids"] == ["OrderStatus"]
        assert repo.get_item("a1", item["knowledge_id"])["linked_term_ids"] == ["OrderStatus"]

        with pytest.raises(ValueError):
            _create(repo, "坏链接", linked_term_ids=["UnknownTerm"])
        with pytest.raises(ValueError):
            _create(repo, "坏形状", linked_term_ids="OrderStatus")
        with pytest.raises(ValueError):
            _create(repo, "空值链接", linked_term_ids=[""])
        # 术语按租户隔离：别家租户查无此术语
        with pytest.raises(ValueError):
            repo.create_knowledge(
                agent_id="a1", title="异租户链接", content="x", category="finance",
                owner_user_id="u1", tenant_id="tenant-x",
                linked_term_ids=["OrderStatus"],
            )

    def testUpdateLinksValidatesAndKeepsStateOnFailure(self, env):
        repo, _store, _registry, _terms = env
        item = _create(repo, "可更新页面", linked_term_ids=["OrderStatus"])
        kid = item["knowledge_id"]
        assert repo.update_knowledge("a1", kid, {"linked_term_ids": ["OrphanMetric"]}) is True
        assert repo.get_item("a1", kid)["linked_term_ids"] == ["OrphanMetric"]

        with pytest.raises(ValueError):
            repo.update_knowledge("a1", kid, {"linked_term_ids": ["UnknownTerm"]})
        assert repo.get_item("a1", kid)["linked_term_ids"] == ["OrphanMetric"]

    def testPageViewResolvesDomainTermsAndDerivedState(self, env):
        repo, _store, _registry, _terms = env
        item = _create(repo, "订单页面", linked_term_ids=["OrderStatus"])
        kid = item["knowledge_id"]

        page = repo.pageView(ALICE, kid)
        assert page["knowledge_id"] == kid
        assert page["page_state"] == "draft"
        assert page["domain"]["category_id"] == "finance"
        assert page["domain"]["name"] == "财务知识"
        assert page["domain"]["reviewer_ids"] == ["u-rev1"]
        assert page["linked_term_ids"] == ["OrderStatus"]
        term = page["linked_terms"][0]
        assert term["term_id"] == "OrderStatus" and term["resolved"] is True
        assert term["label"] == "订单状态" and term["kind"] == "relation"
        assert term["definition"] == "订单流转状态"
        assert page["version_count"] >= 0 and page["revision_count"] >= 0

        # 非属主不可见 → 拒绝
        with pytest.raises(PermissionError):
            repo.pageView(BOB, kid)

        repo.submit_to_public(ALICE, kid)
        assert repo.pageView(ALICE, kid)["page_state"] == "pending_review"
        # 域审核员可读待审页面；别的分类审核员/普通用户仍拒绝
        assert repo.pageView(REV1, kid)["page_state"] == "pending_review"
        with pytest.raises(PermissionError):
            repo.pageView(REV2, kid)
        with pytest.raises(PermissionError):
            repo.pageView(BOB, kid)

        repo.review_public_submission(ADMIN, kid, approve=True)
        assert repo.pageView(BOB, kid)["page_state"] == "published"

        repo.update_knowledge("a1", kid, {"lifecycle_status": "archived"})
        assert repo.pageView(ALICE, kid)["page_state"] == "archived"

    def testUnresolvedLinkedTermIsMarkedNotDropped(self, env):
        repo, store, _registry, _terms = env
        item = _create(repo, "术语消失页面", linked_term_ids=["OrderStatus"])
        with store._lock, store._conn:
            store._conn.execute(
                "DELETE FROM ontology_terms WHERE term_id = ? AND tenant_id = ?",
                ("OrderStatus", "default"),
            )
        page = repo.pageView(ALICE, item["knowledge_id"])
        assert page["linked_term_ids"] == ["OrderStatus"]
        assert page["linked_terms"] == [{"term_id": "OrderStatus", "resolved": False}]

    def testPageViewMissingItemRaisesLookup(self, env):
        repo, _store, _registry, _terms = env
        with pytest.raises(LookupError):
            repo.pageView(ALICE, "no-such-page")


class TestPageAndCuratorApi:
    def _app(self, repo, registry, holder, monkeypatch):
        app = FastAPI()
        app.include_router(knowledge_module.router, prefix=PREFIX)
        app.include_router(knowledge_categories_api.router, prefix=PREFIX + "/categories")
        app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
            lambda: holder["user"]
        app.dependency_overrides[knowledge_auth.get_current_user] = \
            lambda: holder["user"]
        import neurova.api.endpoints.knowledge_core as knowledge_core
        import neurova.api.endpoints.knowledge_sharing as knowledge_sharing

        monkeypatch.setattr(knowledge_core, "get_repository", lambda: repo)
        monkeypatch.setattr(knowledge_sharing, "get_repository", lambda: repo)
        monkeypatch.setattr(knowledge_categories_api, "_registry", lambda: registry)
        return app

    @pytest.fixture
    def api(self, env, tmp_path, monkeypatch):
        repo, store, registry, _terms = env
        holder = {"user": dict(ALICE)}
        app = self._app(repo, registry, holder, monkeypatch)
        yield TestClient(app), holder, repo

    def testCreateUpdateAndGetPageCarryLinkedTerms(self, api):
        client, holder, _repo = api
        resp = client.post(PREFIX, json={
            "title": "订单页面", "content": "订单正文", "category": "finance",
            "linked_term_ids": ["OrderStatus"],
        })
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["linked_term_ids"] == ["OrderStatus"]
        kid = body["knowledge_id"]

        page = client.get(f"{PREFIX}/{kid}/page")
        assert page.status_code == 200, page.text
        data = page.json()
        assert data["page_state"] == "draft"
        assert data["domain"]["reviewer_ids"] == ["u-rev1"]
        assert data["linked_terms"][0]["label"] == "订单状态"

        bad = client.post(PREFIX, json={
            "title": "坏页面", "content": "x", "category": "finance",
            "linked_term_ids": ["NoSuchTerm"],
        })
        assert bad.status_code == 400, bad.text

        upd = client.put(f"{PREFIX}/{kid}", json={"linked_term_ids": ["OrphanMetric"]})
        assert upd.status_code == 200, upd.text
        assert upd.json()["linked_term_ids"] == ["OrphanMetric"]
        badUpd = client.put(f"{PREFIX}/{kid}", json={"linked_term_ids": ["NoSuchTerm"]})
        assert badUpd.status_code == 400, badUpd.text

        holder["user"] = dict(BOB)
        assert client.get(f"{PREFIX}/{kid}/page").status_code == 404
        assert client.get(f"{PREFIX}/no-such-page/page").status_code == 404

    def testCategoryApiAssignsReviewers(self, api):
        client, holder, _repo = api
        holder["user"] = dict(ADMIN)
        resp = client.post(PREFIX + "/categories", json={
            "category_id": "ops", "name": "运营知识", "reviewer_ids": ["u-rev1"],
        })
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["reviewer_ids"] == ["u-rev1"]
        resp = client.put(PREFIX + "/categories/ops", json={"reviewer_ids": ["u-rev2"]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["reviewer_ids"] == ["u-rev2"]

        holder["user"] = dict(ALICE)
        assert client.post(PREFIX + "/categories", json={
            "category_id": "x", "name": "x",
        }).status_code == 403

    def testCategoryReviewerApiReviewFlow(self, api):
        client, holder, _repo = api
        holder["user"] = dict(ALICE)
        kid = client.post(PREFIX, json={
            "title": "财务待审", "content": "正文", "category": "finance",
        }).json()["knowledge_id"]
        assert client.post(f"{PREFIX}/{kid}/submit-public").status_code == 200

        holder["user"] = dict(BOB)
        assert client.get(PREFIX + "/public-submissions").status_code == 403
        assert client.post(f"{PREFIX}/{kid}/review-public",
                           json={"approve": True}).status_code == 403

        holder["user"] = dict(REV2)
        assert client.get(PREFIX + "/public-submissions").json() == []
        assert client.post(f"{PREFIX}/{kid}/review-public",
                           json={"approve": True}).status_code == 403

        holder["user"] = dict(REV1)
        rows = client.get(PREFIX + "/public-submissions").json()
        assert [r["knowledge_id"] for r in rows] == [kid]
        page = client.get(f"{PREFIX}/{kid}/page")
        assert page.status_code == 200, page.text
        assert page.json()["page_state"] == "pending_review"
        resp = client.post(f"{PREFIX}/{kid}/review-public",
                           json={"approve": True, "note": "域审核通过"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["visibility"] == "public"
        assert resp.json()["submission"]["reviewed_by"] == "u-rev1"


class TestReviewerNotification:
    def testSubmitPublicNotifiesCategoryReviewer(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NEUROVA_NOTIFICATIONS_PATH", str(tmp_path / "notifications.json"))
        notif_module.reset_notification_manager()
        seeded = seedAccounts(
            monkeypatch, tmp_path,
            accounts=(("admin", "admin"), ("alice", "user"), ("rev", "user")),
        )
        monkeypatch.setattr(
            "neurova.auth.user_group_model.resolveUserDepartment",
            lambda username, **kw: dict(UNRESTRICTED),
        )
        repo = KnowledgeRepository(str(tmp_path / "kb"))
        store = KnowledgeFactStore(str(tmp_path / "kb" / "knowledge_facts.db"))
        try:
            registry = CategoryRegistry(store)
            registry.create("finance", "财务知识", reviewerIds=[seeded["rev"]], actor="admin")
            monkeypatch.setattr("neurova.knowledge.repository.get_knowledge_repository",
                                lambda: repo)
            monkeypatch.setattr(knowledge_categories_api, "_registry", lambda: registry)

            app = FastAPI()
            app.include_router(knowledge_module.router, prefix=PREFIX)
            aliceUser = {"user_id": seeded["alice"], "username": "alice", "role": "user",
                         "neuser_id": seeded["alice"], "tenant_id": "default"}
            app.dependency_overrides[knowledge_auth.get_current_user_or_service] = \
                lambda: aliceUser
            client = TestClient(app)
            kid = client.post(PREFIX, json={
                "title": "财务待审", "content": "正文", "category": "finance",
            }).json()["knowledge_id"]
            assert client.post(f"{PREFIX}/{kid}/submit-public").status_code == 200
            notes = notif_module.get_notification_manager().get_user_notifications(
                seeded["rev"], limit=20)
            assert any(
                n.notification_type == "kb_review" and n.data.get("knowledge_id") == kid
                for n in notes
            ), "分类审核员必须收到 kb_review 通知"
        finally:
            store.close()
            notif_module.reset_notification_manager()

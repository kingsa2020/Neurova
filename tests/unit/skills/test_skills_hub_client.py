"""
Test cases for neurova.skills.hub_client (install/download only)

F-13：市场搜索/列清单/更新读面已统一到 market_adapters，hub_client 只保留
安装下载链（安装门、URL/包下载、源名安全闸）。
"""
import tempfile
import shutil
from unittest.mock import Mock, patch

import pytest

from neurova.skills.models import SkillSource
from neurova.skills.hub_client import (
    RemoteSkill,
    SkillHubClient,
    _http_timeout,
    _http_retries,
)


class TestSkillSource:
    """Test cases for SkillSource enum."""

    def test_skill_source_values(self):
        assert SkillSource.GITHUB.value == "github"
        assert SkillSource.CLAWHUB.value == "clawhub"
        assert SkillSource.LOBEHUB.value == "lobehub"
        assert SkillSource.LOCAL.value == "local"

    def test_skill_source_members(self):
        """市场源那一段词汇必须齐全，且不多不少。"""
        assert SkillSource.marketSources() == frozenset({
            SkillSource.GITHUB, SkillSource.CLAWHUB, SkillSource.LOBEHUB,
            SkillSource.MODELSCOPE, SkillSource.LOCAL})
        assert not (SkillSource.marketSources() & {
            SkillSource.MARKETPLACE, SkillSource.BUILTIN})

    def test_remote_skill_rejects_install_only_source(self):
        with pytest.raises(ValueError):
            RemoteSkill(name="x", source=SkillSource.MARKETPLACE)


class TestRemoteSkill:
    def test_remote_skill_creation(self):
        skill = RemoteSkill(
            name="test_skill",
            source=SkillSource.GITHUB,
            description="A test skill",
            version="1.0.0",
            author="test_author",
        )
        assert skill.name == "test_skill"
        assert skill.source == SkillSource.GITHUB
        assert skill.description == "A test skill"
        assert skill.version == "1.0.0"
        assert skill.author == "test_author"

    def test_remote_skill_defaults(self):
        skill = RemoteSkill(name="test_skill", source=SkillSource.GITHUB)
        assert skill.description == ""
        assert skill.version == "0.0.0"
        assert skill.download_url == ""

    def test_remote_skill_to_dict(self):
        skill = RemoteSkill(
            name="test_skill", source=SkillSource.GITHUB,
            description="A test skill", version="1.0.0",
        )
        data = skill.to_dict()
        assert data["name"] == "test_skill"
        assert data["source"] == "github"

    def test_remote_skill_from_dict(self):
        skill = RemoteSkill.from_dict({
            "name": "test_skill", "source": "github",
            "description": "A test skill", "version": "1.0.0",
        })
        assert skill.name == "test_skill"
        assert skill.source == SkillSource.GITHUB


class TestSkillHubClient:
    def setup_method(self):
        self.temp_dir = tempfile.mkdtemp()
        self.client = SkillHubClient(base_dir=self.temp_dir, config={"enabled": True})

    def teardown_method(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_skill_hub_client_creation(self):
        assert self.client is not None
        assert hasattr(self.client, "install_skill")

    def test_skill_hub_client_has_proper_attributes(self):
        assert hasattr(self.client, "_base_dir")
        assert hasattr(self.client, "_installed_dir")
        assert hasattr(self.client, "_config")
        assert hasattr(self.client, "_lock")

    def test_install_skill(self):
        self.client._install_from_github = Mock(return_value=True)
        skill = RemoteSkill(
            name="test_skill",
            source=SkillSource.GITHUB,
            download_url="https://github.com/test/test-skill/archive/main.zip",
        )
        result = self.client.install_skill(skill)
        assert result is True
        self.client._install_from_github.assert_called_once()

    def test_market_read_surface_retired_from_hub_client(self):
        for retired in ("search_skills", "list_remote_skills", "update_skill",
                        "get_skill_latest_version"):
            assert not hasattr(self.client, retired), (
                f"{retired} 仍留在 hub_client，与 market_adapters 形成第二套市场读面")


class TestHelperFunctions:
    def test_http_timeout(self):
        timeout = _http_timeout()
        assert isinstance(timeout, (int, float))
        assert timeout > 0

    def test_http_retries(self):
        retries = _http_retries()
        assert isinstance(retries, int)
        assert retries >= 0

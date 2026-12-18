"""
记忆体渲染器测试

覆盖 Phase 3: 体渲染器 (VolumeRenderer)。零生产消费的 NeRF 位置编码器已按 R8
退役（见 tests/unit/security/test_f10_positionalEncodingRetirement.py）。
"""


class TestVolumeRenderer:
    """体渲染器测试"""

    def test_basic_render(self):
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [
                {"memory_id": "m1", "content": "hello", "score": 0.9},
                {"memory_id": "m2", "content": "world", "score": 0.7},
            ],
            "temperature": [
                {"memory_id": "m1", "content": "hello", "score": 0.8},
                {"memory_id": "m3", "content": "foo", "score": 0.6},
            ],
        }
        result = renderer.render(channel_results, intent="factual", limit=5)
        assert len(result) > 0
        assert all(hasattr(r, 'score') for r in result)
        assert all(hasattr(r, 'memory_id') for r in result)

    def test_multi_channel_boost(self):
        """多通道出现的记忆应该分数更高"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [{"memory_id": "m1", "content": "a", "score": 0.8}],
            "temperature": [{"memory_id": "m1", "content": "a", "score": 0.8}],
            "emotion": [{"memory_id": "m2", "content": "b", "score": 0.8}],
        }
        result = renderer.render(channel_results, intent="factual")
        scores = {r.memory_id: r.score for r in result}
        assert scores.get("m1", 0) > scores.get("m2", 0)

    def test_intent_changes_weights(self):
        """不同意图应该产生不同分数"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [{"memory_id": "m1", "content": "a", "score": 0.9}],
            "graph": [{"memory_id": "m2", "content": "b", "score": 0.9}],
        }
        factual = renderer.render(channel_results, intent="factual")
        causal = renderer.render(channel_results, intent="causal")
        factual_m1_score = next(r.score for r in factual if r.memory_id == "m1")
        causal_m1_score = next(r.score for r in causal if r.memory_id == "m1")
        assert factual_m1_score != causal_m1_score

    def test_empty_results(self):
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        result = renderer.render({}, intent="factual")
        assert result == []

    def test_with_attention(self):
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [
                {"memory_id": "m1", "content": "a", "score": 0.9},
                {"memory_id": "m2", "content": "b", "score": 0.8},
            ],
        }
        result = renderer.render_with_attention(channel_results, intent="factual")
        assert len(result) > 0

    def test_channel_scores_detail(self):
        """每个记忆应该记录各通道的贡献"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [{"memory_id": "m1", "content": "a", "score": 0.9}],
            "emotion": [{"memory_id": "m1", "content": "a", "score": 0.7}],
        }
        result = renderer.render(channel_results, intent="factual")
        assert len(result) == 1
        assert "text" in result[0].channel_scores
        assert "emotion" in result[0].channel_scores

    def test_density_ordering(self):
        """高密度通道应该排在前面"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "voice": [{"memory_id": "m1", "content": "a", "score": 0.9}],
            "text": [{"memory_id": "m2", "content": "b", "score": 0.9}],
        }
        result = renderer.render(channel_results, intent="factual")
        assert result[0].memory_id == "m2"

    def test_score_is_positive(self):
        """分数应该为正数"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [{"memory_id": "m1", "content": "a", "score": 0.5}],
        }
        result = renderer.render(channel_results, intent="factual")
        assert all(r.score >= 0 for r in result)

    def test_limit_works(self):
        """limit 参数应该限制返回数量"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer
        renderer = VolumeRenderer()
        channel_results = {
            "text": [{"memory_id": f"m{i}", "content": f"c{i}", "score": 0.5} for i in range(20)],
        }
        result = renderer.render(channel_results, intent="factual", limit=3)
        assert len(result) == 3


class TestIntegration:
    """端到端集成测试"""

    def test_full_pipeline(self):
        """测试完整流程：多通道检索 → 渲染"""
        from neurova.cognitive_layers.memory_layer.volume_renderer import VolumeRenderer

        channel_results = {
            "text": [
                {"memory_id": "m1", "content": "今天很开心", "score": 0.9},
                {"memory_id": "m2", "content": "项目进展顺利", "score": 0.7},
            ],
            "emotion": [
                {"memory_id": "m1", "content": "今天很开心", "score": 0.85},
                {"memory_id": "m3", "content": "收到好消息", "score": 0.8},
            ],
            "temperature": [
                {"memory_id": "m1", "content": "今天很开心", "score": 0.95},
            ],
        }

        renderer = VolumeRenderer()
        result = renderer.render(channel_results, intent="factual", limit=5)

        assert len(result) == 3
        assert result[0].memory_id == "m1"
        assert result[0].score > result[1].score

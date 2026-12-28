# -*- coding: utf-8 -*-
"""SRT 时间戳单源契约（审计 §5 SRT 时间戳收口）。"""

from neurova.core.time_utils import formatSrtTimestamp


class TestFormatSrtTimestamp:
    def test_zero(self):
        assert formatSrtTimestamp(0) == "00:00:00,000"

    def test_rounding_and_rollover(self):
        assert formatSrtTimestamp(3661.2346) == "01:01:01,235"
        assert formatSrtTimestamp(59.9996) == "00:01:00,000"

    def test_privateDuplicatesRetired(self):
        import neurova.aigc_studio.services as services
        import neurova.collaboration.neurflow.drama_nodes as drama

        assert not hasattr(services, "_fmt_srt_ts"), "services 仍带重复 SRT 时间戳实现"
        assert not hasattr(drama, "_fmt_srt_ts"), "drama_nodes 仍带重复 SRT 时间戳实现"

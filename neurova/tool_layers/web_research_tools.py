# -*- coding: utf-8 -*-
"""Web 搜索、天气、抓取与深研工具族。"""
import asyncio
from typing import Callable, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)
_executorLogger = get_logger("neurova.tool_executor")

__all__ = ["WebResearchToolsMixin"]


class WebResearchToolsMixin:
    async def _execute_web_search(self, params: Dict) -> Dict:
        """执行网页搜索（P1-2：settings.searxng_url 配置自托管实例时优先 searxng
        JSON API，失败回退 Bing HTML；backend 字段诚实标注实际来源）。"""
        query = params.get("query") or params.get("q") or params.get("keywords", "")
        if not query:
            return {"error": "缺少搜索查询"}

        searxng_url = ""
        try:
            from neurova.shared_config import get_shared_config_manager

            searxng_url = str(get_shared_config_manager().get_settings().get("searxng_url") or "").strip()
        except Exception as e:  # noqa: BLE001 - 设置不可达回退默认后端，不阻断搜索
            logger.warning("读取 searxng_url 设置失败，回退默认后端: %s", e)
        if searxng_url:
            try:
                text = await asyncio.to_thread(self._searxng_search, query, searxng_url)
                return {"query": query, "results": text, "backend": "searxng"}
            except Exception as e:
                logger.warning("searxng 搜索失败（%s），回退 Bing", e)

        try:
            import urllib.parse
            # BUGFIX: 原生 google.com/search 页面需 JS 渲染且反爬，静态抓取拿不到摘要。
            # 改用 Bing HTML 接口（对无 JS 请求返回可解析的 b_caption / b_lineclamp 摘要）。
            url = f"https://www.bing.com/search?q={urllib.parse.quote(query)}&setlang=zh-hans"
            # P2-11 修复: 阻塞抓取移入线程池，不得卡死事件循环
            html = await asyncio.to_thread(self._blocking_fetch, url, "Mozilla/5.0")
            # 优先提取 b_caption 下的 <p>（Bing 摘要），退化为任意 <p>
            import re
            snippets = re.findall(r'<div[^>]*class="b_caption"[^>]*>[\s\S]*?<p[^>]*>(.*?)</p>', html, re.DOTALL)
            if not snippets:
                snippets = re.findall(r'<p[^>]*class="[^"]*"[^>]*>(.*?)</p>', html, re.DOTALL)
            text = re.sub(r'<[^>]+>', '', ' '.join(snippets[:5]))
            text = re.sub(r'\s+', ' ', text).strip()[:500]
            backend = "searxng_fallback_bing" if searxng_url else "bing"
            return {"query": query, "results": text or f"搜索 '{query}' 完成，但未能提取摘要。请直接告诉用户搜索结果。", "backend": backend}
        except Exception as e:
            return {"query": query, "results": f"搜索 '{query}' 时出错: {e}"}

    async def _execute_weather(self, params: Dict) -> Dict:
        """执行天气查询"""
        location = params.get("location") or params.get("city") or params.get("query", "")
        if not location:
            return {"error": "缺少地点信息"}
        try:
            import urllib.parse
            # 使用 wttr.in 天气服务。
            # BUGFIX: 必须用非浏览器 UA。wttr.in 对 Mozilla/5.0 等浏览器 UA 返回完整 HTML 网页，
            # 导致 format=3 / lang=zh 参数失效，返回一整页 HTML 污染结果。
            # 使用 curl UA 才能得到 format=3 的精简文本（如 "许昌: 🌦️ +80°F"）。
            url = f"https://wttr.in/{urllib.parse.quote(location)}?format=3&lang=zh"
            # P2-11 修复: 阻塞抓取移入线程池，不得卡死事件循环
            text = (await asyncio.to_thread(self._blocking_fetch, url, "curl/8.5.0")).strip()
            # 兜底：极少数代理/部署环境下即使 curl UA 仍返回 HTML，则从中提取天气行
            if "<html" in text.lower() or "&lt;" in text:
                text = self._html_to_text(text)[:200]
            return {"location": location, "weather": text}
        except Exception as e:
            return {"location": location, "error": f"天气查询失败: {e}"}

    async def _execute_web_fetch(self, params: Dict) -> Dict:
        """抓取网页正文并转纯文本（仅 http/https，拒绝 file:// 等本地协议）"""
        import urllib.parse

        url = (params.get("url") or "").strip()
        if not url:
            return {"error": "缺少 url 参数"}
        scheme = urllib.parse.urlparse(url).scheme.lower()
        if scheme not in ("http", "https"):
            return {"url": url, "error": f"不支持的协议: {scheme or '(空)'}，仅支持 http/https"}
        # SSRF 单源校验（url_guard）：web_fetch 的 url 由模型/用户完全指定，
        # 私网/环回/链路本地目标 fail-closed（不合规以 error 诚实回，不吞）
        from neurova.security.url_guard import resolvePublicUrl

        try:
            resolvePublicUrl(url)
        except ValueError as e:
            # 回带 url：调用方按"哪一条失败"归因，不许错误字典丢字段。
            return {"url": url, "error": f"URL 未通过出站安全校验: {e}"}
        try:
            max_chars = int(params.get("max_chars", 8000))
        except (TypeError, ValueError):
            max_chars = 8000

        try:
            # 阻塞抓取走线程池（复用 P2-11 的 _blocking_fetch），不卡事件循环
            html = await asyncio.to_thread(
                self._blocking_fetch,
                url,
                "Mozilla/5.0",
                15,
                url_validator=resolvePublicUrl,
            )
            text = self._html_to_text(html)
            return {
                "url": url,
                "content": text[:max_chars],
                "chars": len(text),
                "truncated": len(text) > max_chars,
            }
        except Exception as e:
            return {"url": url, "error": f"网页抓取失败: {e}"}

    async def _execute_deep_research(self, params: Dict) -> Dict:
        """深度研究采集器（P1-1）：多子查询检索 → 去重 → 抓正文摘录 → 编号引用料包。

        并发扇出（复核修正 2026-09-12）：原逐查询/逐源串行，最坏 5×10s 检索 +
        15×15s 抓取 = 275s，必撞 run_with_timeout 默认 60s 中途转后台（断点）。
        改为检索并发 + 抓取限流并发（信号量 6），配合 TOOL_TIMEOUTS_S 放宽与
        转后台提示；单查询/单源失败各自降级，不吞整体。
        """
        query = str(params.get("query") or "").strip()
        if not query:
            return {"error": "缺少 query 参数"}

        sub_queries = params.get("sub_queries") or []
        if not isinstance(sub_queries, list):
            sub_queries = [str(sub_queries)]
        # 检索面：query 本身 + 拆解角度，去重、限量（≤5 次检索，防刷）
        queries = [query] + [str(q).strip() for q in sub_queries if str(q).strip()]
        queries = list(dict.fromkeys(queries))[:5]

        try:
            max_sources = int(params.get("max_sources") or 6)
        except (TypeError, ValueError):
            max_sources = 6
        max_sources = max(1, min(max_sources, 15))

        # 1) 并发检索（return_exceptions 隔离单查询失败），再跨查询按 URL 去重
        search_lists = await asyncio.gather(
            *(asyncio.to_thread(self._search_structured, q) for q in queries),
            return_exceptions=True,
        )
        seen: Dict[str, Dict] = {}
        search_errors = []
        for q, res in zip(queries, search_lists):
            if isinstance(res, BaseException):
                search_errors.append(f"{q}: {res}")
                continue
            for r in res:
                url = r["url"]
                if url not in seen and len(seen) < max_sources:
                    seen[url] = {"title": r["title"], "url": url, "snippet": r["snippet"]}

        # 2) 限流并发抓正文（信号量 6 防瞬时打爆目标站），单源失败诚实剔除
        sem = asyncio.Semaphore(6)

        async def _grab(meta: Dict):
            async with sem:
                try:
                    fetched = await self._execute_web_fetch({"url": meta["url"], "max_chars": 600})
                except Exception:  # noqa: BLE001 - 单源异常不影响整包
                    return None
            content = (fetched.get("content") or "").strip()
            if fetched.get("error") or not content:
                return None
            return {"title": meta["title"], "url": meta["url"], "excerpt": content[:600]}

        grabs = await asyncio.gather(*(_grab(m) for m in seen.values()))
        sources = [{**g, "index": i} for i, g in enumerate((x for x in grabs if x), start=1)]

        citation_block = "\n".join(f"[{s['index']}] {s['title']} — {s['url']}" for s in sources)
        result = {
            "query": query,
            "sub_queries": queries[1:],
            "sources": sources,
            "citation_block": citation_block,
            "message": (
                "未采集到可用源（搜索无结果或全部抓取失败）" if not sources
                else f"已采集 {len(sources)} 个源，请基于 excerpt 综合撰写带 [n] 编号引用的报告"
            ),
        }
        if search_errors:
            result["search_errors"] = search_errors
        return result

    @staticmethod
    def _blocking_fetch(
        url: str,
        user_agent: str,
        timeout: int = 10,
        url_validator: Optional[Callable[[str], object]] = None,
    ) -> str:
        """阻塞式 HTTP 抓取 — 只允许经 asyncio.to_thread 在线程池中调用。

        P2-11 修复: urllib.request.urlopen 是阻塞调用（最长卡 timeout 秒），
        原实现直接在事件循环中执行，会卡死整个服务（所有并发会话/心跳全停摆）。
        TLS 指纹走共享层 neurova.http_fetch（curl_cffi 浏览器指纹优先，urllib 兜底）。
        """
        from neurova import http_fetch

        return http_fetch.fetch_text(
            url, user_agent, timeout, url_validator=url_validator
        )

    def _searxng_search(self, query: str, base_url: str) -> str:
        """searxng 自托管实例 JSON 检索（P1-2）。返回拼好的摘要文本。

        非法响应（非 JSON / 无 results 键 / format=json 未在实例端开启）
        抛 ValueError——由调用方决定回退，不静默吞错。
        """
        import json
        import urllib.parse

        url = f"{base_url.rstrip('/')}/search?{urllib.parse.urlencode({'q': query, 'format': 'json'})}"
        from neurova.security.url_guard import resolvePublicUrl

        raw = self._blocking_fetch(url, "Mozilla/5.0", timeout=10,
                                   url_validator=resolvePublicUrl)
        try:
            payload = json.loads(raw)
        except ValueError:
            raise ValueError("searxng 响应非 JSON（实例端需启用 format=json）")
        if not isinstance(payload, dict) or "results" not in payload:
            raise ValueError("searxng 响应缺少 results 字段")
        lines = []
        for r in (payload.get("results") or [])[:5]:
            title = str(r.get("title") or "").strip()
            content = str(r.get("content") or "").strip()
            rurl = str(r.get("url") or "").strip()
            if title or content:
                lines.append(f"{title} — {content} ({rurl})" if rurl else f"{title} — {content}")
        return "\n".join(lines)

    @staticmethod
    def _html_to_text(html: str) -> str:
        """HTML 转纯文本：解析器级剥离 script/style/标签，压缩空白。

        CodeQL py/bad-tag-filter：正则剥 tag 可被 <<script> 畸形嵌套绕过，
        改用标准库 HTMLParser 状态机（convert_charrefs 顺带完成全部实体解码，
        替代原先手工的 5 个实体 replace）。
        """
        import re
        from html.parser import HTMLParser

        class _TextExtractor(HTMLParser):
            _SKIP = {"script", "style"}

            def __init__(self) -> None:
                super().__init__(convert_charrefs=True)
                self._parts = []
                self._skip_depth = 0

            def handle_starttag(self, tag, attrs) -> None:
                if tag in self._SKIP:
                    self._skip_depth += 1
                self._parts.append(" ")

            def handle_endtag(self, tag) -> None:
                if tag in self._SKIP and self._skip_depth > 0:
                    self._skip_depth -= 1
                self._parts.append(" ")

            def handle_data(self, data) -> None:
                if self._skip_depth == 0 and data:
                    self._parts.append(data)

        parser = _TextExtractor()
        parser.feed(html)
        lines = [ln.strip() for ln in "".join(parser._parts).splitlines()]
        text = "\n".join(ln for ln in lines if ln)
        return re.sub(r"\n{3,}", "\n\n", text).strip()

    def _search_structured(self, query: str) -> list:
        """一次检索返回结构化结果 [{title,url,snippet}]（searxng 优先，回退 Bing HTML）。

        同步方法（内部走 _blocking_fetch），调用方须置于线程池。
        返回空列表 = 无结果（诚实，不抛错）；网络失败向上抛由调用方按源降级。
        """
        import json
        import re
        import urllib.parse

        searxng_url = ""
        try:
            from neurova.shared_config import get_shared_config_manager

            searxng_url = str(get_shared_config_manager().get_settings().get("searxng_url") or "").strip()
        except Exception:  # noqa: BLE001 - 设置不可达回退 Bing
            searxng_url = ""

        if searxng_url:
            try:
                u = f"{searxng_url.rstrip('/')}/search?{urllib.parse.urlencode({'q': query, 'format': 'json'})}"
                from neurova.security.url_guard import resolvePublicUrl

                payload = json.loads(self._blocking_fetch(
                    u, "Mozilla/5.0", timeout=10, url_validator=resolvePublicUrl))
                out = []
                for r in payload.get("results", []):
                    url = str(r.get("url") or "").strip()
                    if url:
                        out.append({
                            "title": str(r.get("title") or "").strip() or url,
                            "url": url,
                            "snippet": str(r.get("content") or "").strip(),
                        })
                return out
            except Exception:
                pass  # searxng 不可用 → 落 Bing

        # Bing 结构化解析（b_algo 结果块：标题链接 + 摘要）
        bing = f"https://www.bing.com/search?q={urllib.parse.quote(query)}&setlang=zh-hans"
        html = self._blocking_fetch(bing, "Mozilla/5.0", timeout=10)
        results = []
        for block in re.findall(r'<li class="b_algo"[\s\S]*?</li>', html):
            m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>([\s\S]*?)</a>', block)
            if not m:
                continue
            url = m.group(1).strip()
            title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            sm = re.search(r'<p[^>]*>([\s\S]*?)</p>', block)
            snippet = re.sub(r"<[^>]+>", "", sm.group(1)).strip() if sm else ""
            if url.startswith("http"):
                results.append({"title": title or url, "url": url, "snippet": snippet[:300]})
        return results

    async def _web_reach_call(self, tool_name: str, params: Dict) -> Dict:
        """Web Reach 统一分发。阻塞网络/子进程调用放线程池，避免卡事件循环。"""
        import asyncio as _asyncio

        params = params or {}
        try:
            from neurova.web_reach import (
                bilibili_search,
                browser_read,
                rss_read,
                social_search,
                v2ex_hot,
                web_read,
                youtube_transcript,
            )

            if tool_name == "youtube_transcript":
                url = str(params.get("url") or "").strip()
                if not url:
                    return {"error": "缺少 url 参数"}
                return await _asyncio.to_thread(youtube_transcript, url)
            if tool_name == "browser_read":
                session_id = params.get("session_id")
                if session_id:
                    # 续读：纯内存切片，url 可省略、零网络
                    return await _asyncio.to_thread(
                        browser_read,
                        session_id=str(session_id),
                        offset=params.get("offset"),
                    )
                url = str(params.get("url") or "").strip()
                if not url:
                    return {"error": "缺少 url 参数（或传 session_id 续读）"}
                timeout = float(params.get("timeout", 30))
                chunk_size = params.get("chunk_size")
                return await _asyncio.to_thread(
                    browser_read, url, timeout,
                    chunk_size=int(chunk_size) if chunk_size else None,
                )
            if tool_name == "bilibili_search":
                query = str(params.get("query") or "").strip()
                if not query:
                    return {"error": "缺少 query 参数"}
                return await _asyncio.to_thread(bilibili_search, query, int(params.get("limit", 5)))
            if tool_name == "rss_read":
                url = str(params.get("url") or "").strip()
                if not url:
                    return {"error": "缺少 url 参数"}
                return await _asyncio.to_thread(rss_read, url, int(params.get("limit", 10)))
            if tool_name == "v2ex_hot":
                return await _asyncio.to_thread(v2ex_hot, int(params.get("limit", 10)))
            if tool_name == "social_search":
                platform = str(params.get("platform") or "").strip()
                query = str(params.get("query") or "").strip()
                if not platform or not query:
                    return {"error": "缺少 platform 或 query 参数"}
                return await _asyncio.to_thread(social_search, platform, query)
            return {"error": f"未知 web_reach 工具: {tool_name}"}
        except Exception as e:
            _executorLogger.error("web_reach 工具 %s 执行失败: %s", tool_name, e)
            return {"error": f"web_reach 工具执行失败: {str(e)}"}

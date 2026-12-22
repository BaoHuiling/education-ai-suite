import requests
import logging
from urllib.parse import quote

from utils.config_loader import config
from utils.transcript_parser import parse_transcript_lines, build_topic_text

logger = logging.getLogger(__name__)

# Explicitly bypass any system/corporate proxy for localhost calls.
# The content-search service runs on 127.0.0.1; going through a proxy
# causes 403 Forbidden responses from the proxy itself.
_NO_PROXY = {"http": None, "https": None}

_BIZ_SUCCESS = 20000
_BIZ_ALREADY_EXISTS = 40901


class ContentSearchError(RuntimeError):
    """Content Search answered, but with a business error or a malformed body."""


class ContentSearchClient:
    """Thin synchronous client for the content-search microservice.

    Ingest endpoint:  POST /api/v1/object/ingest-text
    Search endpoint:  POST /api/v1/object/search
    """

    def __init__(self):
        host = config.content_search.host_addr
        port = config.content_search.port
        self.base_url = f"http://{host}:{port}"
        self.ingest_url = f"{self.base_url}/api/v1/object/ingest-text"
        self.search_url = f"{self.base_url}/api/v1/object/search"
        self.session_artifact_url = f"{self.base_url}/api/v1/object/ingest-session-artifact"

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _data(response) -> dict:
        """The `data` of a Content Search envelope; business errors arrive as HTTP 200."""
        response.raise_for_status()
        body = response.json()
        if body.get("code", _BIZ_SUCCESS) != _BIZ_SUCCESS:
            raise ContentSearchError(body.get("message") or f"content search error {body.get('code')}")
        return body.get("data") or {}

    @staticmethod
    def _map_results(raw_results: list) -> list:
        results = []
        for item in raw_results:
            meta = item.get("meta", {})
            if item.get("score") is not None:
                score = float(item["score"]) / 100.0
            else:
                score = 1.0 - float(item.get("distance", 1.0))
            results.append({
                "score": score,
                "session_id": meta.get("session_id", ""),
                "topic": meta.get("topic", ""),
                "start_time": meta.get("start_time"),
                "end_time": meta.get("end_time"),
                "text": meta.get("text", ""),
            })
        return results

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def ingest_topics(self, session_id: str, topics: list, transcript_text: str) -> int:
        """Ingest LLM-generated topics into the content-search service.

        The LLM segmentation is the chunking step.  Each topic is sent as a
        single document (``ingest-text`` embeds it as one vector, no further
        splitting).  ``source: topic-search`` is the tag that later scopes
        retrieval to timestamped transcriptions only, excluding other
        content-search artifacts (video frames, PDFs, etc.).

        Returns the number of topics successfully ingested.
        """
        if not self.delete_session_topics(session_id):
            logger.warning(
                "Content-search topic ingest skipped for session %s: earlier topics could not be "
                "removed, and re-ingesting would duplicate them.", session_id,
            )
            return 0

        transcript_lines = parse_transcript_lines(transcript_text)
        ingested = 0

        for topic in topics:
            raw_text = build_topic_text(topic, transcript_lines)
            if not raw_text.strip():
                continue

            payload = {
                "text": f"Topic: {topic['topic']}. {raw_text}",
                "meta": {
                    "source": "topic-search",
                    "session_id": session_id,
                    "topic": topic["topic"],
                    "start_time": topic["start_time"],
                    "end_time": topic["end_time"],
                    "text": raw_text,
                },
            }

            try:
                response = requests.post(self.ingest_url, json=payload, timeout=30.0, proxies=_NO_PROXY)
                response.raise_for_status()
                ingested += 1
            except Exception as e:
                logger.warning(
                    "Content-search ingest failed for topic '%s': %s",
                    topic.get("topic", ""), e,
                )

        logger.info(
            "Content-search ingest: %d/%d topics ingested for session %s",
            ingested, len(topics), session_id,
        )
        return ingested

    def delete_session_topics(self, session_id: str) -> bool:
        """Remove the session's topic-search vectors; False if Content Search could not confirm it."""
        url = f"{self.base_url}/api/v1/object/sessions/{quote(session_id, safe='')}/topics"
        try:
            response = requests.delete(url, timeout=60.0, proxies=_NO_PROXY)
            removed = self._data(response).get("vectors_deleted", 0)
        except Exception as e:
            logger.warning("Content-search topic cleanup failed for session %s: %s", session_id, e)
            return False
        if removed:
            logger.info("Content-search: removed %d earlier topic vector(s) of session %s", removed, session_id)
        return True

    def search_topics(self, query: str, top_k: int = 5) -> list | None:
        """Search for topics relevant to *query* across all ingested sessions."""
        payload = {
            "query": query,
            "max_num_results": top_k,
            "filter": {
                "source": "topic-search",
            },
        }

        try:
            response = requests.post(self.search_url, json=payload, timeout=15.0, proxies=_NO_PROXY)
            response.raise_for_status()
            data = response.json()
            raw_results = data.get("data", {}).get("results", [])
            return self._map_results(raw_results)
        except Exception as e:
            logger.warning("Content-search search failed: %s", e)
            return None

    def ingest_session_artifact(self, session_id: str, artifact: str, text: str, meta: dict) -> str | None:
        """Submit a session transcript/summary for indexing; returns the Content Search task id.

        None when the session's own key already holds identical content. Identical content
        indexed as another file yields a COMPLETED task: the session is attached to that file.
        """
        payload = {"session_id": session_id, "artifact": artifact, "text": text, "meta": meta}
        response = requests.post(self.session_artifact_url, json=payload, timeout=60.0, proxies=_NO_PROXY)
        response.raise_for_status()
        if response.json().get("code") == _BIZ_ALREADY_EXISTS:
            return None
        task_id = self._data(response).get("task_id")
        if not task_id:
            raise ContentSearchError("ingest-session-artifact returned no task_id")
        return str(task_id)

    def get_task(self, task_id: str) -> dict:
        """`{task_id, status, result}`; status is QUEUED/PROCESSING/COMPLETED/FAILED."""
        url = f"{self.base_url}/api/v1/task/query/{quote(task_id, safe='')}"
        response = requests.get(url, timeout=15.0, proxies=_NO_PROXY)
        return self._data(response)

    def session_artifacts(self, session_id: str) -> dict:
        """`{artifact: {sha256, indexed}}` for each artifact Content Search holds of the session."""
        url = f"{self.base_url}/api/v1/object/sessions/{quote(session_id, safe='')}/artifacts"
        response = requests.get(url, timeout=30.0, proxies=_NO_PROXY)
        return self._data(response).get("artifacts") or {}

    def delete_session(self, session_id: str) -> bool:
        """Remove everything Content Search indexed for a session; False if it held nothing."""
        url = f"{self.base_url}/api/v1/object/sessions/{quote(session_id, safe='')}"
        response = requests.delete(url, timeout=60.0, proxies=_NO_PROXY)
        if response.status_code == 404:
            return False
        self._data(response)
        return True

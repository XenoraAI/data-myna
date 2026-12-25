"""Builds the services once and hands them to the routers."""
from llm.client import LlmClient
from service.agent_service import AgentService
from service.cross_service import CrossService
from service.datasource_service import DatasourceService
from service.editor_service import EditorService
from service.quality_service import QualityService
from service.sql_query_service import SqlQueryService

TENANT = "local"  # one user, one computer
llm = LlmClient()
queries = SqlQueryService(llm=llm)
sources = DatasourceService(queries, llm=llm)
agent = AgentService(queries, llm=llm)
cross = CrossService(queries)
quality = QualityService(queries)
editor = EditorService(queries, llm=llm, sources=sources)

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from backend.adapters.ai import OpenAIGateway
from backend.adapters.artifacts import FilesystemArtifactStore, NullArtifactStore
from backend.adapters.embedding import SentenceTransformerEmbedding
from backend.adapters.graph import Neo4jGraphRepository, Neo4jMigrationVerifier
from backend.adapters.oidc import OIDCIdentityProvider
from backend.adapters.postgres import PostgresDatabase
from backend.adapters.system import SystemClock, TimeOrderedIdGenerator
from backend.adapters.vector import PgVectorStore
from backend.core.config import Settings
from backend.core.config import settings as default_settings
from backend.graph.manager import GraphManager
from backend.graph.migrations import Neo4jMigrationRunner
from backend.graph.schema import SchemaRegistry
from backend.ports import (
    AccessKeyStorePort,
    AIGateway,
    ArtifactStore,
    CanonJournalPort,
    CanonRepositoryPort,
    CanonWriterPort,
    Clock,
    ContentSafetyPort,
    CredentialVaultPort,
    DatabasePort,
    EmbeddingPort,
    GraphRepository,
    IdentityProviderPort,
    IdGenerator,
    MediaProcessingStorePort,
    MediaStorePort,
    MigrationVerifier,
    MultimodalEmbeddingPort,
    ObjectStorePort,
    ProviderUsagePort,
    RateLimiterPort,
    SchemaRegistryPort,
    SchemaVersionStorePort,
    TenancyStorePort,
    VectorStorePort,
    WorkspacePurgePort,
)

if TYPE_CHECKING:
    from backend.adapters.embedding_site import SiteEmbedder
    from backend.adapters.objects_r2 import ObjectTransferService, PostgresObjectEnvelopeStore
    from backend.adapters.world_open_data import WorldOpenDataPort
    from backend.api.mcp_server import McpSessionStore
    from backend.services.access_key_service import AccessKeyService
    from backend.services.agent_runtime import AgentLoopRunner
    from backend.services.agent_tools import AgentToolRegistry
    from backend.services.ai_routing_service import AiRoutingService
    from backend.services.assist_session_service import AssistSessionService
    from backend.services.assistant_settings_service import (
        AssistantSettingsService,
        AssistBudget,
    )
    from backend.services.audit_notices import AuditNoticeService
    from backend.services.audit_schedules import AuditScheduleService
    from backend.services.auth_service import AuthService
    from backend.services.beat_sheet_service import BeatSheetService
    from backend.services.beta_reader_service import BetaReaderService
    from backend.services.canon_archive import CanonArchiveService
    from backend.services.canon_assertion_service import CanonAssertionService
    from backend.services.canon_entity_service import CanonEntityService
    from backend.services.canon_equivalence import CanonEquivalenceService
    from backend.services.canon_history_service import CanonHistoryService
    from backend.services.character_service import CharacterService
    from backend.services.character_voice_service import CharacterVoiceService
    from backend.services.comment_service import CommentService
    from backend.services.connector_service import ConnectorService
    from backend.services.consistency_runs import ConsistencyRunService
    from backend.services.context_service import ContextService
    from backend.services.conversation_service import ConversationService
    from backend.services.correction_plans import CorrectionPlanService
    from backend.services.credential_service import CredentialService
    from backend.services.delegation_service import DelegationService
    from backend.services.embedding_index import EmbeddingIndexService
    from backend.services.finding_proposals import FindingProposalService
    from backend.services.gpu_routing import GpuRoutingService
    from backend.services.graph_archive_upgrade import GraphArchiveUpgradeService
    from backend.services.job_runner import JobRunner
    from backend.services.knowledge_service import KnowledgeService
    from backend.services.lora_service import LoraService
    from backend.services.manuscript_service import ManuscriptService
    from backend.services.media_observations import MediaObservationService
    from backend.services.media_search import MediaSearchService
    from backend.services.media_service import MediaService
    from backend.services.merge_service import MergeService
    from backend.services.model_capabilities import ModelCapabilityService
    from backend.services.mutation_service import MutationService
    from backend.services.outbox_consumer import OutboxConsumer
    from backend.services.pacing_service import PacingService
    from backend.services.passage_index import PassageIndex
    from backend.services.plan_service import PlanService
    from backend.services.planning_help import PlanningHelpService
    from backend.services.projection_service import GraphProjectionService
    from backend.services.projection_worker import ProjectionWorker
    from backend.services.read_models import ReadModelConsumer, ReadModelService
    from backend.services.research_service import ResearchService
    from backend.services.review_bundles import ReviewBundleService
    from backend.services.review_dismissals import ReviewDismissalService
    from backend.services.revision_inbox import RevisionInboxService
    from backend.services.rule_service import RuleService
    from backend.services.rule_workflow import RuleWorkflow
    from backend.services.scene_plan_card import ScenePlanCardService
    from backend.services.scene_reading import SceneReadingService
    from backend.services.scene_summaries import SceneSummaryService
    from backend.services.schema_service import SchemaService
    from backend.services.scoped_dismissals import ScopedDismissalService
    from backend.services.site_search import SiteSearchService
    from backend.services.source_service import SourceService
    from backend.services.story_time_service import StoryTimeService
    from backend.services.studio_service import StudioService
    from backend.services.subagent_audit import SubagentAuditService
    from backend.services.tenancy_service import TenancyService
    from backend.services.usage_service import ProviderUsageService
    from backend.services.visual_service import VisualService
    from backend.services.voice_service import VoiceService
    from backend.services.what_if_agent import WhatIfAgentService
    from backend.services.what_if_audit import WhatIfAudit
    from backend.services.what_if_service import WhatIfService
    from backend.services.world_research_service import WorldResearchService


def _late_wired() -> Any:
    """Placeholder default for fields populated later during build_container()."""
    return None


@dataclass
class Container:
    settings: Settings
    graph: GraphRepository
    vectors: VectorStorePort
    embeddings: EmbeddingPort
    ai: AIGateway
    schema_registry: SchemaRegistryPort
    clock: Clock
    ids: IdGenerator
    artifacts: ArtifactStore
    neo4j_migrations: MigrationVerifier
    database: DatabasePort | None = None
    objects: ObjectStorePort = field(default_factory=_late_wired)
    character_service: CharacterService = field(default_factory=_late_wired)
    identity_provider: IdentityProviderPort | None = None
    auth_service: AuthService = field(default_factory=_late_wired)
    tenancy: TenancyStorePort = field(default_factory=_late_wired)
    tenancy_service: TenancyService = field(default_factory=_late_wired)
    rate_limiter: RateLimiterPort = field(default_factory=_late_wired)
    credentials: CredentialVaultPort = field(default_factory=_late_wired)
    credential_service: CredentialService = field(default_factory=_late_wired)
    usage: ProviderUsagePort = field(default_factory=_late_wired)
    usage_service: ProviderUsageService = field(default_factory=_late_wired)
    schema_versions: SchemaVersionStorePort = field(default_factory=_late_wired)
    schema_service: SchemaService = field(default_factory=_late_wired)
    journal: CanonJournalPort = field(default_factory=_late_wired)
    canon_writer: CanonWriterPort = field(default_factory=_late_wired)
    canon_repository: CanonRepositoryPort = field(default_factory=_late_wired)
    mutation_service: MutationService = field(default_factory=_late_wired)
    projection_service: GraphProjectionService = field(default_factory=_late_wired)
    outbox_consumer: OutboxConsumer = field(default_factory=_late_wired)
    canon_entity_service: CanonEntityService = field(default_factory=_late_wired)
    plan_service: PlanService = field(default_factory=_late_wired)
    sources: Any = None
    source_service: SourceService = field(default_factory=_late_wired)
    rules: Any = None
    rule_service: RuleService = field(default_factory=_late_wired)
    canon_assertion_service: CanonAssertionService = field(default_factory=_late_wired)
    canon_history_service: CanonHistoryService = field(default_factory=_late_wired)
    story_clocks: Any = None
    story_time_service: StoryTimeService = field(default_factory=_late_wired)
    what_if_service: WhatIfService = field(default_factory=_late_wired)
    knowledge_service: KnowledgeService = field(default_factory=_late_wired)
    passage_store: Any = None
    manifests: Any = None
    passage_index: PassageIndex = field(default_factory=_late_wired)
    context_service: ContextService = field(default_factory=_late_wired)
    jobs: Any = None
    job_runner: JobRunner = field(default_factory=_late_wired)
    projection_worker: ProjectionWorker = field(default_factory=_late_wired)
    studio_store: Any = None
    studio_service: StudioService = field(default_factory=_late_wired)
    # A draft's words while the model writes them (SCN-002).
    job_streams: Any = None
    # What each model can take (CTX-013).
    model_capabilities: ModelCapabilityService = field(default_factory=_late_wired)
    # Checks kept as runs (CON-001).
    consistency_run_store: Any = None
    consistency_runs: ConsistencyRunService = field(default_factory=_late_wired)
    # Advisory findings dismissed on a proposal in review (CON-016).
    review_dismissals: ReviewDismissalService = field(default_factory=_late_wired)
    # Dismissals for a character or a stretch of the story (CON-016).
    scoped_dismissals: ScopedDismissalService = field(default_factory=_late_wired)
    scene_reading: SceneReadingService = field(default_factory=_late_wired)
    scene_plan_card: ScenePlanCardService = field(default_factory=_late_wired)
    # The assistant's help with a scene's plan: intent and bridge scenes (STY-003, STY-004).
    planning_help: PlanningHelpService = field(default_factory=_late_wired)
    scene_summaries: SceneSummaryService = field(default_factory=_late_wired)
    media_store: MediaStorePort = field(default_factory=_late_wired)
    archive_service: CanonArchiveService = field(default_factory=_late_wired)
    media_service: MediaService = field(default_factory=_late_wired)
    # What a model saw in pictures, reviewed; pictures in context (AST-005, CTX-013).
    observation_store: Any = None
    media_observations: MediaObservationService = field(default_factory=_late_wired)
    # Picture processing: its state store and the limited decoder (AST-003, AST-006).
    media_processing: MediaProcessingStorePort = field(default_factory=_late_wired)
    image_processor: Any = None
    equivalence_service: CanonEquivalenceService = field(default_factory=_late_wired)
    canon_character_workflow: RuleWorkflow = field(default_factory=_late_wired)
    assist_sessions: Any = None
    assist_session_service: AssistSessionService = field(default_factory=_late_wired)
    # The assistant's kept threads and the record of suggestion runs (AST-EXP-005/007/013/017).
    conversation_store: Any = None
    conversation_service: ConversationService = field(default_factory=_late_wired)
    # Merging two entries by hand: a preview, then a reviewed change (AST-EXP-017).
    merge_service: MergeService = field(default_factory=_late_wired)
    ai_settings: Any = None
    allowances: Any = None
    # How much the assistant may do and spend on its own (CON-009, OPS-002, AST-EXP-011).
    assistant_settings_store: Any = None
    assistant_settings: AssistantSettingsService = field(default_factory=_late_wired)
    assist_budget: AssistBudget = field(default_factory=_late_wired)
    # Keep the safe ones for me: the author's rules and what was kept (AST-EXP-015).
    delegation_store: Any = None
    delegation_service: DelegationService = field(default_factory=_late_wired)
    graph_upgrade_service: GraphArchiveUpgradeService = field(default_factory=_late_wired)
    # Personal access keys for other assistants, and the MCP endpoint's check (QRY-003).
    access_keys: AccessKeyStorePort = field(default_factory=_late_wired)
    access_key_service: AccessKeyService = field(default_factory=_late_wired)
    # A model on the author's own computer (SCN-002A).
    connector_store: Any = None
    connector_service: ConnectorService = field(default_factory=_late_wired)
    # Search by meaning in model generations (CTX-011/CTX-012): the typed embedder, the
    # generation store, building/switching, and picture search for the context.
    multimodal_embedder: MultimodalEmbeddingPort | None = None
    embedding_index: Any = None
    embedding_index_service: EmbeddingIndexService = field(default_factory=_late_wired)
    media_search: MediaSearchService = field(default_factory=_late_wired)
    # The site's search setup kept on a page (its service, model, size and sealed key).
    site_search_store: Any = None
    site_search_service: SiteSearchService = field(default_factory=_late_wired)
    site_embedder: SiteEmbedder | None = None
    # The story's ready views, their builder and replay checks (QRY-001).
    read_model_store: Any = None
    read_models: ReadModelService = field(default_factory=_late_wired)
    read_model_consumer: ReadModelConsumer = field(default_factory=_late_wired)
    # The author's voice, audits on a schedule, correction plans, what-if comparisons and
    # proposals from findings (CON-018, CON-011, CON-010).
    voice_service: VoiceService = field(default_factory=_late_wired)
    audit_schedules: AuditScheduleService = field(default_factory=_late_wired)
    # Notices for the author when a scheduled audit finishes (CON-011).
    audit_notices: AuditNoticeService = field(default_factory=_late_wired)
    correction_plans: CorrectionPlanService = field(default_factory=_late_wired)
    what_if_audit: WhatIfAudit = field(default_factory=_late_wired)
    finding_proposals: FindingProposalService = field(default_factory=_late_wired)
    # Client-side encrypted R2 object metadata and GPU transfer descriptors (ADR-026).
    object_envelopes: PostgresObjectEnvelopeStore | None = None
    object_transfers: ObjectTransferService | None = None
    # Bounded internal agent harness (ADR-027).
    agent_run_store: Any = None
    agent_tools: AgentToolRegistry = field(default_factory=_late_wired)
    agent_runtime: AgentLoopRunner = field(default_factory=_late_wired)
    comment_store: Any = None
    comment_service: CommentService = field(default_factory=_late_wired)
    research_store: Any = None
    research_service: ResearchService = field(default_factory=_late_wired)
    what_if_agent: WhatIfAgentService = field(default_factory=_late_wired)
    review_bundles: ReviewBundleService = field(default_factory=_late_wired)
    subagent_audit: SubagentAuditService = field(default_factory=_late_wired)
    # Two-tier GPU routing and canon-grounded visual media (ADR-028).
    gpu_store: Any = None
    gpu_adapter: Any = None
    gpu_routing: GpuRoutingService = field(default_factory=_late_wired)
    visual_service: VisualService = field(default_factory=_late_wired)
    lora_service: LoraService = field(default_factory=_late_wired)
    # Hybrid per-role AI routing, custom endpoints, and optional hosted safety (ADR-029).
    ai_routing_store: Any = None
    ai_routing_service: AiRoutingService = field(default_factory=_late_wired)
    content_safety: ContentSafetyPort = field(default_factory=_late_wired)
    workspace_purge: WorkspacePurgePort = field(default_factory=_late_wired)
    # Human-writer workflows: character voices, beats, revision inbox, pacing, beta reader (ADR-031).
    character_voice_store: Any = None
    character_voice_service: CharacterVoiceService = field(default_factory=_late_wired)
    beat_sheet_service: BeatSheetService = field(default_factory=_late_wired)
    revision_inbox_service: RevisionInboxService = field(default_factory=_late_wired)
    pacing_service: PacingService = field(default_factory=_late_wired)
    beta_reader_store: Any = None
    beta_reader_service: BetaReaderService = field(default_factory=_late_wired)
    manuscript_service: ManuscriptService = field(default_factory=_late_wired)
    # Real-world research & parallel worldbuilding (ADR-032, WLD-001).
    world_open_data: WorldOpenDataPort | None = None
    world_research_store: Any = None
    world_research_service: WorldResearchService = field(default_factory=_late_wired)
    # Stateful Streamable HTTP + SSE MCP session store (ADR-033).
    mcp_sessions: McpSessionStore = field(default_factory=_late_wired)

    async def aclose(self) -> None:
        if self.job_runner is not None:
            await self.job_runner.stop()
        if self.projection_worker is not None:
            await self.projection_worker.stop()
        self.graph.close()
        await self.ai.aclose()
        if self.identity_provider is not None:
            await self.identity_provider.aclose()
        if self.world_open_data is not None:
            await self.world_open_data.aclose()
        if self.database is not None:
            await self.database.aclose()


def _build_core_container(
    resolved: Settings,
) -> tuple[Container, GraphManager, PostgresDatabase, OpenAIGateway, OIDCIdentityProvider]:
    manager = GraphManager(resolved)
    artifacts: ArtifactStore = (
        FilesystemArtifactStore(resolved.ARTIFACT_STORE_DIR)
        if resolved.ENABLE_DEBUG_ARTIFACTS
        else NullArtifactStore()
    )
    from backend.adapters.objects import FilesystemObjectStore
    from backend.adapters.objects_r2 import (
        EncryptedR2ObjectStore,
        ObjectTransferService,
        PostgresObjectEnvelopeStore,
    )

    object_envelopes: PostgresObjectEnvelopeStore | None = None
    objects: ObjectStorePort
    if resolved.OBJECT_STORE_BACKEND == "r2":
        object_envelopes = PostgresObjectEnvelopeStore(resolved.postgres_dsn_psycopg)
        objects = EncryptedR2ObjectStore(
            endpoint_url=resolved.r2_endpoint_url,
            bucket=resolved.R2_BUCKET,
            access_key_id=resolved.R2_ACCESS_KEY_ID,
            secret_access_key=resolved.R2_SECRET_ACCESS_KEY,
            envelopes=object_envelopes,
            kek=resolved.OBJECT_STORAGE_KEK,
            key_version=resolved.OBJECT_STORAGE_KEK_VERSION,
            previous_keks=resolved.previous_object_keks,
            region=resolved.R2_REGION,
        )
    else:
        objects = FilesystemObjectStore(resolved.OBJECT_STORE_DIR)
    object_transfers = ObjectTransferService(
        objects=objects,
        ttl_seconds=resolved.OBJECT_TRANSFER_TTL_SECONDS,
    )

    embeddings = SentenceTransformerEmbedding(
        model_name=resolved.EMBEDDING_MODEL_NAME,
        dimension=resolved.EMBEDDING_DIMENSION,
    )
    from backend.adapters.embedding import build_multimodal_embedder
    from backend.adapters.embedding_generations import PgEmbeddingIndexStore
    from backend.adapters.embedding_site import SiteEmbedder
    from backend.adapters.site_search import SiteSearchStore

    startup_embedder = build_multimodal_embedder(resolved, embeddings)
    site_search_store = SiteSearchStore(
        resolved.postgres_dsn_psycopg,
        kek=resolved.CREDENTIAL_KEK,
        key_version=resolved.CREDENTIAL_KEK_VERSION,
        previous_keks=resolved.previous_credential_keks,
    )
    # The delegating embedder follows the site's setup without a restart: server
    # settings first, then a setup saved on the page, then the server's own model.
    multimodal_embedder = SiteEmbedder(
        settings=resolved, store=site_search_store, built_in=startup_embedder
    )
    embedding_index = PgEmbeddingIndexStore(resolved.postgres_dsn_psycopg)
    database = PostgresDatabase(resolved)
    identity_provider = OIDCIdentityProvider(
        issuer=resolved.OIDC_ISSUER,
        client_id=resolved.OIDC_CLIENT_ID,
        client_secret=resolved.OIDC_CLIENT_SECRET,
        scopes=resolved.oidc_scopes,
    )

    openai_gateway = OpenAIGateway(
        api_key=resolved.OPENAI_API_KEY,
        default_model=resolved.AI_MODEL,
        provider=resolved.AI_PROVIDER,
        base_url=resolved.AI_BASE_URL,
        image_input=resolved.AI_IMAGE_INPUT,
        image_max_count=resolved.AI_IMAGE_MAX_COUNT,
        image_max_bytes=resolved.AI_IMAGE_MAX_BYTES,
        image_types=frozenset(
            part.strip() for part in resolved.AI_IMAGE_TYPES.split(",") if part.strip()
        ),
        image_providers=frozenset(
            part.strip() for part in resolved.AI_IMAGE_PROVIDERS.split(",") if part.strip()
        ),
        streaming=resolved.AI_STREAMING,
    )

    container = Container(
        settings=resolved,
        graph=Neo4jGraphRepository(manager),
        vectors=PgVectorStore(
            resolved.postgres_dsn_psycopg,
            multimodal_embedder,
            # The delegating embedder's space changes, so no fixed size is asserted here;
            # the embedder's own size is authoritative.
            dimension=None,
            index=embedding_index,
        ),
        embeddings=embeddings,
        ai=openai_gateway,
        schema_registry=SchemaRegistry(resolved.CUSTOM_SCHEMA_PATH),
        clock=SystemClock(),
        ids=TimeOrderedIdGenerator(),
        artifacts=artifacts,
        objects=objects,
        object_envelopes=object_envelopes,
        object_transfers=object_transfers,
        neo4j_migrations=Neo4jMigrationVerifier(Neo4jMigrationRunner(manager.driver)),
        database=database,
        identity_provider=identity_provider,
        multimodal_embedder=multimodal_embedder,
        embedding_index=embedding_index,
        site_search_store=site_search_store,
        site_embedder=multimodal_embedder,
    )

    return container, manager, database, openai_gateway, identity_provider


def _wire_identity_and_credentials(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
    openai_gateway: OpenAIGateway,
    identity_provider: OIDCIdentityProvider,
) -> Any:
    from backend.adapters.identity_store import (
        PostgresIdentityStore,
        PostgresLoginAttemptStore,
        PostgresSessionStore,
    )
    from backend.adapters.tenancy_store import PostgresTenancyStore
    from backend.services.auth_service import AuthService
    from backend.services.character_service import CharacterService
    from backend.services.tenancy_service import TenancyService

    identity_store = PostgresIdentityStore(database.session_factory)
    session_store = PostgresSessionStore(database.session_factory)
    container.character_service = CharacterService(
        graph=container.graph,
        ai=container.ai,
        embeddings=container.embeddings,
        schema_registry=container.schema_registry,
        artifacts=container.artifacts,
    )
    container.auth_service = AuthService(
        settings=resolved,
        identity_provider=identity_provider,
        identity_store=identity_store,
        session_store=session_store,
        login_attempt_store=PostgresLoginAttemptStore(database.session_factory),
    )
    container.tenancy = PostgresTenancyStore(database.session_factory)
    from backend.adapters.rate_limit import PostgresRateLimiter

    container.rate_limiter = PostgresRateLimiter(database.session_factory)

    from backend.adapters.credentials import PostgresCredentialVault
    from backend.adapters.usage import PostgresProviderUsageStore
    from backend.domain.usage import UsageLimit
    from backend.services.credential_service import CredentialService
    from backend.services.usage_service import ProviderUsageService

    container.credentials = PostgresCredentialVault(
        database.session_factory,
        kek=resolved.CREDENTIAL_KEK,
        key_version=resolved.CREDENTIAL_KEK_VERSION,
        previous_keks=resolved.previous_credential_keks,
    )
    container.usage = PostgresProviderUsageStore(database.session_factory)

    from backend.adapters.assist_store import PostgresAssistSessionStore

    container.assist_sessions = PostgresAssistSessionStore(database.session_factory)

    from backend.adapters.ai_settings_store import PostgresAiSettingsStore

    container.ai_settings = PostgresAiSettingsStore(database.session_factory)
    from backend.adapters.allowance_store import PostgresAllowanceStore

    container.allowances = PostgresAllowanceStore(database.session_factory)

    from backend.adapters.source_store import PostgresSourceStore

    container.sources = PostgresSourceStore(database.session_factory)
    from backend.adapters.rule_store import PostgresRuleStore

    container.rules = PostgresRuleStore(database.session_factory)

    from backend.adapters.purge import StoreWorkspacePurge

    purger = StoreWorkspacePurge(
        graph=container.graph,
        vectors=container.vectors,
        credentials=container.credentials,
        usage=container.usage,
        objects=container.objects,
        artifacts=container.artifacts,
        assist=container.assist_sessions,
        ai_settings=container.ai_settings,
        allowances=container.allowances,
        sources=container.sources,
        rules=container.rules,
    )
    container.workspace_purge = purger
    container.tenancy_service = TenancyService(
        container.tenancy,
        identity_store=identity_store,
        session_store=session_store,
        rate_limiter=container.rate_limiter,
        settings=resolved,
        purger=purger,
    )
    from backend.adapters.access_key_store import PostgresAccessKeyStore
    from backend.api.mcp_server import McpSessionStore
    from backend.services.access_key_service import AccessKeyService

    container.mcp_sessions = McpSessionStore()
    container.access_keys = PostgresAccessKeyStore(database.session_factory)
    purger.attach_access_keys(container.access_keys)
    container.access_key_service = AccessKeyService(
        container.access_keys,
        tenancy=container.tenancy_service,
        identity_store=identity_store,
        rate_limiter=container.rate_limiter,
        settings=resolved,
        on_revoke=container.mcp_sessions.revoke_key,
    )
    container.credential_service = CredentialService(
        container.credentials,
        tenancy=container.tenancy_service,
        ai_settings=container.ai_settings,
        ai=container.ai,
        # AI_MODEL has always been the hosted OpenRouter model; it stays its suggestion.
        default_models={"openrouter": resolved.AI_MODEL} if resolved.is_hosted else {},
    )
    from backend.adapters.connector_store import PostgresConnectorStore
    from backend.services.connector_service import ConnectorService

    container.connector_store = PostgresConnectorStore(database.session_factory)
    purger.attach_connector(container.connector_store)
    container.connector_service = ConnectorService(
        container.connector_store,
        tenancy=container.tenancy_service,
        rate_limiter=container.rate_limiter,
        ai_settings=container.ai_settings,
        settings=resolved,
        answer_seconds=resolved.CONNECTOR_ANSWER_SECONDS,
    )
    container.credential_service.attach_devices(container.connector_service)
    openai_gateway.attach_devices(container.connector_service)
    container.usage_service = ProviderUsageService(
        container.usage,
        allowances=container.allowances,
        limit=UsageLimit(
            per_job_token_limit=resolved.PROVIDER_PER_JOB_TOKEN_LIMIT,
            per_job_cost_limit=resolved.PROVIDER_PER_JOB_COST_LIMIT,
            period_seconds=resolved.PROVIDER_PERIOD_SECONDS,
            period_token_limit=resolved.PROVIDER_PERIOD_TOKEN_LIMIT,
            period_cost_limit=resolved.PROVIDER_PERIOD_COST_LIMIT,
        ),
    )

    return purger


def _wire_canon_and_story_services(
    container: Container,
    resolved: Settings,
    manager: GraphManager,
    database: PostgresDatabase,
    purger: Any,
) -> None:
    from backend.adapters.schema_store import PostgresSchemaVersionStore
    from backend.services.schema_service import SchemaService

    container.schema_versions = PostgresSchemaVersionStore(database.session_factory)
    container.schema_service = SchemaService(
        container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.adapters.journal import PostgresCanonJournal

    container.journal = PostgresCanonJournal(database.session_factory)

    from backend.adapters.canon_repository import PostgresCanonRepository

    container.canon_repository = PostgresCanonRepository(database.session_factory)

    from backend.adapters.canon_writer import Neo4jCanonWriter
    from backend.adapters.media_store import PostgresMediaStore
    from backend.services.mutation_service import MutationService

    container.canon_writer = Neo4jCanonWriter(manager)
    # Project/workspace deletion must also erase canon and its projection.
    purger.attach_canon(canon=container.canon_repository, canon_writer=container.canon_writer)
    container.media_store = PostgresMediaStore(database.session_factory)
    from backend.domain.validation import AuthoritativeValidator
    from backend.services.rule_service import RuleService

    container.rule_service = RuleService(
        container.rules,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.mutation_service = MutationService(
        container.journal,
        container.canon_repository,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        schema_store=container.schema_versions,
        media=container.media_store,
        # The author's own story rules: they can warn about a change, never stop it.
        validator=AuthoritativeValidator(evaluators=[container.rule_service]),
    )
    from backend.services.canon_entity_service import CanonEntityService

    container.canon_entity_service = CanonEntityService(
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.services.plan_service import PlanService

    container.plan_service = PlanService(
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.services.source_service import SourceService

    container.source_service = SourceService(
        container.sources,
        reader=container.canon_repository,
        entities=container.canon_entity_service,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.services.canon_assertion_service import CanonAssertionService

    container.canon_assertion_service = CanonAssertionService(
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.adapters.story_clock import PostgresStoryClockStore
    from backend.services.story_time_service import StoryTimeService

    container.story_clocks = PostgresStoryClockStore(database.session_factory)
    container.plan_service.clocks = container.story_clocks
    container.story_time_service = StoryTimeService(
        reader=container.canon_repository,
        clocks=container.story_clocks,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.services.knowledge_service import KnowledgeService

    container.knowledge_service = KnowledgeService(
        reader=container.canon_repository,
        mutation=container.mutation_service,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        journal=container.journal,
        clocks=container.story_clocks,
    )
    from backend.adapters.passage_store import (
        PostgresManifestStore,
        PostgresPassageQueue,
        PostgresPassageStore,
    )
    from backend.services.context_service import ContextService
    from backend.services.passage_index import PassageIndex

    container.passage_store = PostgresPassageStore(database.session_factory)
    container.manifests = PostgresManifestStore(database.session_factory)
    container.passage_index = PassageIndex(
        # Texts wait here and the background worker reads them in (CTX-005).
        queue=PostgresPassageQueue(database.session_factory),
        store=container.passage_store,
        sources=container.source_service,
        reader=container.canon_repository,
        journal=container.journal,
        # Whether passages are embedded follows the typed embedder (CTX-011).
        embeddings=container.multimodal_embedder,
        vectors=container.vectors,
    )
    container.source_service.passages = container.passage_index
    container.context_service = ContextService(
        reader=container.canon_repository,
        plan=container.plan_service,
        rules=container.rules,
        sources=container.source_service,
        passages=container.passage_index,
        passage_store=container.passage_store,
        manifests=container.manifests,
        clocks=container.story_clocks,
        tenancy=container.tenancy_service,
        journal=container.journal,
        local_mode=not resolved.is_hosted,
    )


def _wire_studio_and_projections(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
    openai_gateway: OpenAIGateway,
) -> None:
    from backend.adapters.job_store import PostgresJobStore
    from backend.adapters.studio_store import PostgresStudioStore
    from backend.services.job_runner import JobRunner
    from backend.services.studio_service import StudioService
    from backend.services.what_if_service import WhatIfService

    container.jobs = PostgresJobStore(database.session_factory)
    container.job_runner = JobRunner(
        store=container.jobs,
        journal=container.journal,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.studio_store = PostgresStudioStore(database.session_factory)
    container.context_service.studio = container.studio_store
    container.studio_service = StudioService(
        store=container.studio_store,
        sources=container.source_service,
        plan=container.plan_service,
        context=container.context_service,
        reader=container.canon_repository,
        journal=container.journal,
        jobs=container.jobs,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.studio_service.register_jobs()
    # What each model can take, by name (CTX-013): the operator's table over providers'
    # public lists, kept in PostgreSQL and read at most once a day.
    from backend.adapters.model_capability_store import PostgresModelCapabilityStore
    from backend.services.model_capabilities import ModelCapabilityService

    container.model_capabilities = ModelCapabilityService(
        table=resolved.AI_MODEL_CAPABILITIES,
        store=PostgresModelCapabilityStore(database.session_factory),
        read_lists=resolved.AI_MODEL_LIST,
    )
    openai_gateway.attach_models(container.model_capabilities)
    # What a request would send and where, shown first (CTX-013).
    from backend.services.send_preview import SendPreviewService

    container.studio_service.previews = SendPreviewService(
        settings=resolved, credentials=container.credential_service, ai=container.ai
    )
    # Drafts shown as they are written (SCN-002); words left by a stopped server are
    # cleared every few minutes.
    from backend.adapters.stream_store import PostgresJobStreamStore

    container.job_streams = PostgresJobStreamStore(database.session_factory)
    container.studio_service.streams = container.job_streams
    container.job_runner.every(300.0, container.job_streams.sweep)
    from backend.adapters.consistency_run_store import PostgresConsistencyRunStore
    from backend.services.consistency_runs import ConsistencyRunService

    container.consistency_run_store = PostgresConsistencyRunStore(database.session_factory)
    container.consistency_runs = ConsistencyRunService(
        store=container.consistency_run_store, studio=container.studio_service
    )
    container.studio_service.runs = container.consistency_runs
    from backend.adapters.review_dismissal_store import PostgresReviewDismissalStore
    from backend.services.review_dismissals import ReviewDismissalService

    container.review_dismissals = ReviewDismissalService(
        store=PostgresReviewDismissalStore(database.session_factory),
        mutations=container.mutation_service,
        rules=container.rules,
    )
    from backend.adapters.scoped_dismissal_store import PostgresScopedDismissalStore
    from backend.services.scoped_dismissals import ScopedDismissalService

    container.scoped_dismissals = ScopedDismissalService(
        store=PostgresScopedDismissalStore(database.session_factory),
        studio=container.studio_service,
    )
    container.studio_service.scoped = container.scoped_dismissals
    # Which scene a text holds, so names are read as that scene reads them (CTX-016).
    container.source_service.studio = container.studio_service
    container.what_if_service = WhatIfService(
        journal=container.journal,
        canon=container.canon_repository,
        mutation=container.mutation_service,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.services.projection_service import GraphProjectionService

    container.projection_service = GraphProjectionService(
        canon=container.canon_repository, writer=container.canon_writer
    )
    from backend.services.outbox_consumer import OutboxConsumer

    container.outbox_consumer = OutboxConsumer(
        journal=container.journal, projector=container.projection_service
    )
    from backend.services.projection_worker import ProjectionWorker

    container.projection_worker = ProjectionWorker(
        journal=container.journal,
        consumer=container.outbox_consumer,
        passages=container.passage_index,
    )
    from backend.adapters.read_model_store import PostgresReadModelStore
    from backend.services.read_models import ReadModelConsumer, ReadModelService

    container.read_model_store = PostgresReadModelStore(database.session_factory)
    container.read_model_consumer = ReadModelConsumer(
        store=container.read_model_store, reader=container.canon_repository
    )
    container.read_models = ReadModelService(
        store=container.read_model_store,
        reader=container.canon_repository,
        journal=container.journal,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    # The views follow the story in the loop that keeps the graph up to date; the
    # timeline and the reader's journey answer from them once they are verified.
    container.projection_worker.read_models = container.read_model_consumer
    container.story_time_service.views = container.read_models
    container.knowledge_service.views = container.read_models
    from backend.services.canon_history_service import CanonHistoryService

    container.canon_history_service = CanonHistoryService(
        canon=container.canon_repository,
        journal=container.journal,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        mutation=container.mutation_service,
    )
    from backend.adapters.delegation_store import PostgresDelegationStore
    from backend.services.delegation_service import DelegationService

    container.delegation_store = PostgresDelegationStore(database.session_factory)
    container.delegation_service = DelegationService(
        container.delegation_store,
        mutation=container.mutation_service,
        reader=container.canon_repository,
        history=container.canon_history_service,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.mutation_service.delegation = container.delegation_service


def _wire_media_and_workflows(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
) -> None:
    from datetime import timedelta

    from backend.adapters.image_processor import ProcessorLimits, SubprocessImageProcessor
    from backend.adapters.media_store import PostgresMediaProcessingStore
    from backend.services.media_service import MAX_PICTURE_BYTES, MediaService

    container.media_processing = PostgresMediaProcessingStore(database.session_factory)
    if resolved.MEDIA_PROCESSING_ENABLED:
        container.image_processor = SubprocessImageProcessor(
            ProcessorLimits(
                max_bytes=MAX_PICTURE_BYTES,
                max_pixels=resolved.MEDIA_MAX_PIXELS,
                max_dimension=resolved.MEDIA_MAX_DIMENSION,
                memory_bytes=resolved.MEDIA_WORKER_MEMORY_BYTES,
                cpu_seconds=resolved.MEDIA_WORKER_CPU_SECONDS,
                timeout_seconds=resolved.MEDIA_WORKER_TIMEOUT_SECONDS,
                sandbox=resolved.MEDIA_WORKER_SANDBOX,
            ),
            concurrency=resolved.MEDIA_WORKER_CONCURRENCY,
        )
    container.media_service = MediaService(
        media=container.media_store,
        objects=container.objects,
        mutation=container.mutation_service,
        reader=container.canon_repository,
        journal=container.journal,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        processing=container.media_processing,
        processor=container.image_processor,
        runner=container.job_runner,
        quota_bytes=resolved.MEDIA_WORKSPACE_QUOTA_BYTES,
        orphan_grace=timedelta(hours=max(1, resolved.MEDIA_ORPHAN_GRACE_HOURS)),
    )
    container.media_service.register_jobs()
    from backend.adapters.observation_store import PostgresObservationStore
    from backend.services.media_observations import MediaObservationService

    container.observation_store = PostgresObservationStore(database.session_factory)
    container.media_observations = MediaObservationService(
        store=container.observation_store,
        media=container.media_service,
        reader=container.canon_repository,
        mutation=container.mutation_service,
        journal=container.journal,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        studio=container.studio_service,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.media_observations.register_jobs()
    container.context_service.pictures = container.media_observations
    from backend.services.rule_workflow import RuleWorkflow

    container.canon_character_workflow = RuleWorkflow(
        ai=container.ai,
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        model=resolved.AI_MODEL,
        clocks=container.story_clocks,
        passages=container.passage_store,
    )
    from backend.services.scene_reading import SceneReadingService

    container.scene_reading = SceneReadingService(
        studio=container.studio_service,
        store=container.studio_store,
        sources=container.source_service,
        workflow=container.canon_character_workflow,
        canon=container.canon_repository,
        journal=container.journal,
        runner=container.job_runner,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        jobs=container.jobs,
    )
    container.scene_reading.register_jobs()
    from backend.services.scene_plan_card import ScenePlanCardService

    container.scene_plan_card = ScenePlanCardService(
        studio=container.studio_service,
        sources=container.source_service,
        mutation=container.mutation_service,
        canon=container.canon_repository,
        journal=container.journal,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.scene_plan_card.register_jobs()
    from backend.services.planning_help import PlanningHelpService

    container.planning_help = PlanningHelpService(
        studio=container.studio_service,
        plan=container.plan_service,
        sources=container.source_service,
        mutation=container.mutation_service,
        canon=container.canon_repository,
        reader=container.canon_repository,
        journal=container.journal,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.planning_help.register_jobs()
    from backend.adapters.passage_store import PostgresSceneSummaryStore
    from backend.services.scene_summaries import SceneSummaryService

    # Summaries of scenes, a layer of the scene's context (CTX-006).
    container.scene_summaries = SceneSummaryService(
        store=PostgresSceneSummaryStore(database.session_factory),
        studio=container.studio_service,
        sources=container.source_service,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.scene_summaries.register_jobs()
    container.context_service.summaries = container.scene_summaries
    from backend.adapters.part_summary_store import PostgresPartSummaryStore
    from backend.services.scene_summaries import PartSummaryService

    # Summaries of whole arcs and beats, on the scenes' kept summaries (CTX-006).
    container.scene_summaries.parts = PartSummaryService(
        store=PostgresPartSummaryStore(database.session_factory),
        scenes=container.scene_summaries,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.scene_summaries.parts.register_jobs()
    from backend.services.assist_session_service import AssistSessionService

    container.assist_session_service = AssistSessionService(
        container.assist_sessions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.adapters.conversation_store import PostgresConversationStore
    from backend.services.conversation_service import ConversationService

    container.conversation_store = PostgresConversationStore(database.session_factory)
    container.conversation_service = ConversationService(
        container.conversation_store,
        journal=container.journal,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    # Link suggestions and Change anything find entries by meaning when a model for
    # search is configured (AST-EXP-007, AST-EXP-017); without one they use the listing.
    container.canon_character_workflow.embedder = container.multimodal_embedder
    from backend.services.merge_service import MergeService

    container.merge_service = MergeService(
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.adapters.assistant_settings_store import PostgresAssistantSettingsStore
    from backend.services.assistant_settings_service import AssistantSettingsService, AssistBudget

    container.assistant_settings_store = PostgresAssistantSettingsStore(database.session_factory)
    container.assistant_settings = AssistantSettingsService(
        container.assistant_settings_store,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.assist_budget = AssistBudget(container.assistant_settings, container.assist_sessions)
    container.studio_service.controls = container.assistant_settings


def _wire_archives_and_search(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
) -> None:
    from backend.services.graph_archive_upgrade import GraphArchiveUpgradeService

    container.graph_upgrade_service = GraphArchiveUpgradeService(
        mutation=container.mutation_service,
        reader=container.canon_repository,
        schema_store=container.schema_versions,
    )
    from backend.services.canon_equivalence import CanonEquivalenceService

    container.equivalence_service = CanonEquivalenceService(
        canon=container.canon_repository,
        journal=container.journal,
        writer=container.canon_writer,
    )
    from backend.services.canon_archive import CanonArchiveService

    container.archive_service = CanonArchiveService(
        canon=container.canon_repository,
        journal=container.journal,
        schemas=container.schema_versions,
        media=container.media_store,
        objects=container.objects,
        projector=container.projection_service,
        equivalence=container.equivalence_service,
        tenancy=container.tenancy_service,
        audit=container.tenancy,
        canon_writer=container.canon_writer,
        local_mode=not resolved.is_hosted,
        sources=container.sources,
        rules=container.rules,
        clocks=container.story_clocks,
        studio=container.studio_store,
        assists=container.assist_sessions,
    )
    # Smaller copies of pictures stay out of an archive; a restore queues them again.
    container.archive_service.pictures = container.media_service
    container.archive_service.scene_summaries = container.scene_summaries
    # The assistant's kept threads travel with the archive (AST-EXP-017).
    container.archive_service.assistant_threads = container.conversation_service
    from backend.services.run_archive import RunArchive

    # Checks kept as runs travel with the archive (CON-001).
    container.archive_service.check_runs = RunArchive(container.consistency_run_store)
    from backend.services.dismissal_archive import DismissalArchive

    # Dismissals on the review screen and beyond one scene travel with it too (CON-016).
    container.archive_service.dismissal_archive = DismissalArchive(
        review=container.review_dismissals.store, scoped=container.scoped_dismissals.store
    )
    container.archive_service.picture_notes = container.media_observations
    from backend.services.embedding_index import (
        EmbeddingIndexService,
        wire_media,
        wire_observations,
    )
    from backend.services.media_search import MediaSearchService

    container.embedding_index_service = EmbeddingIndexService(
        index=container.embedding_index,
        embedder=container.multimodal_embedder,
        objects=container.objects,
        passages=container.passage_index,
        runner=container.job_runner,
        # Marked parts of pictures are cut in the limited picture worker (CTX-012).
        cropper=container.image_processor,
    )
    container.embedding_index_service.register_jobs()
    from backend.services.site_search import SiteSearchService

    container.site_search_service = SiteSearchService(
        settings=resolved,
        store=container.site_search_store,
        embedder=container.site_embedder,
        index=container.embedding_index_service,
    )
    # Catching the search index up in the background, when switched on (CTX-012).
    container.embedding_index_service.schedule_catch_up(
        container.job_runner, resolved.SEARCH_INDEX_CATCH_UP_MINUTES
    )
    container.media_search = MediaSearchService(
        index=container.embedding_index, embedder=container.multimodal_embedder
    )
    wire_media(container.media_service, container.embedding_index_service)
    # The media page finds pictures by their reviewed descriptions and by meaning (AST-007).
    container.media_service.observation_store = container.observation_store
    container.media_service.search = container.media_search
    # Reviewed captions, and notes an archive restores, reach the index at once.
    wire_observations(container.media_observations, container.embedding_index_service)
    # Pictures found by meaning join the scene's context after the linked ones (CTX-013).
    container.context_service.search = container.media_search
    from backend.adapters.notice_store import PostgresNoticeStore
    from backend.adapters.voice_audit_store import (
        PostgresAuditScheduleStore,
        PostgresCorrectionPlanStore,
        PostgresVoiceBaselineStore,
    )
    from backend.services.voice_audit_wiring import wire_voice_and_audits

    wire_voice_and_audits(
        container,
        baselines=PostgresVoiceBaselineStore(database.session_factory),
        schedules=PostgresAuditScheduleStore(database.session_factory),
        corrections=PostgresCorrectionPlanStore(database.session_factory),
        model=resolved.AI_MODEL,
        notices=PostgresNoticeStore(database.session_factory),
    )
    from backend.adapters.agent_run_store import PostgresAgentRunStore
    from backend.adapters.comment_store import PostgresCommentStore
    from backend.adapters.research import HttpResearchAdapter, PostgresResearchStore
    from backend.services.agent_harness_wiring import wire_agent_harness

    wire_agent_harness(
        container,
        run_store=PostgresAgentRunStore(database.session_factory),
        comment_store=PostgresCommentStore(database.session_factory),
        research_store=PostgresResearchStore(
            database.session_factory,
            kek=resolved.CREDENTIAL_KEK,
            kek_version=resolved.CREDENTIAL_KEK_VERSION,
            previous_keks=resolved.previous_credential_keks,
        ),
        research_adapter=HttpResearchAdapter(),
        model=resolved.AI_MODEL,
    )


def _wire_gpu_and_ai_routing(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
    openai_gateway: OpenAIGateway,
    purger: Any,
) -> None:
    from backend.adapters.gpu_http import HttpGpuMediaAdapter
    from backend.adapters.gpu_store import PostgresGpuStore
    from backend.services.gpu_routing import GpuRoutingService

    container.gpu_store = PostgresGpuStore(
        database.session_factory,
        kek=resolved.CREDENTIAL_KEK,
        key_version=resolved.CREDENTIAL_KEK_VERSION,
        previous_keks=resolved.previous_credential_keks,
    )
    container.gpu_adapter = HttpGpuMediaAdapter()
    container.gpu_routing = GpuRoutingService(
        store=container.gpu_store,
        hosted_mode=resolved.is_hosted,
    )
    purger.attach_gpu(container.gpu_store)
    from backend.services.visual_service import VisualService, register_visual_tools

    container.visual_service = VisualService(
        store=container.gpu_store,
        routing=container.gpu_routing,
        adapter=container.gpu_adapter,
        objects=container.objects,
        image_processor=container.image_processor,
        media_service=container.media_service,
        reader=container.canon_repository,
        journal=container.journal,
        runner=container.job_runner,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.visual_service.register_jobs()
    register_visual_tools(container.agent_tools, container.visual_service)
    from backend.services.lora_service import LoraService

    container.lora_service = LoraService(
        store=container.gpu_store,
        routing=container.gpu_routing,
        adapter=container.gpu_adapter,
        objects=container.objects,
        visual_service=container.visual_service,
        image_processor=container.image_processor,
        runner=container.job_runner,
        ai=container.ai,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
        model=resolved.AI_MODEL,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
    )
    container.lora_service.register_jobs()
    container.archive_service.comment_store = container.comment_store
    container.archive_service.research_store = container.research_store
    container.archive_service.gpu_store = container.gpu_store
    container.media_service.gpu_store = container.gpu_store
    from backend.adapters.ai_routing_store import PostgresAiRoutingStore
    from backend.adapters.content_safety import HttpModerationContentSafety, NoopContentSafety
    from backend.services.ai_routing_service import AiRoutingService

    container.ai_routing_store = PostgresAiRoutingStore(
        database.session_factory,
        kek=resolved.CREDENTIAL_KEK,
        kek_version=resolved.CREDENTIAL_KEK_VERSION,
        previous_keks=resolved.previous_credential_keks,
    )
    container.ai_routing_service = AiRoutingService(
        container.ai_routing_store,
        settings=resolved,
        tenancy=container.tenancy_service,
        credentials=container.credential_service,
        ai=container.ai,
        devices=container.connector_service,
    )
    container.credential_service.attach_ai_routing(container.ai_routing_service)
    purger.attach_ai_routing(container.ai_routing_store)
    if (
        resolved.is_hosted
        and resolved.CONTENT_SAFETY_MODE == "openai_moderation"
        and resolved.CONTENT_SAFETY_BASE_URL.strip()
    ):
        container.content_safety = HttpModerationContentSafety(
            base_url=resolved.CONTENT_SAFETY_BASE_URL.strip(),
            api_key=resolved.CONTENT_SAFETY_API_KEY.strip(),
            model=resolved.CONTENT_SAFETY_MODEL.strip() or "omni-moderation-latest",
            check_text=resolved.CONTENT_SAFETY_CHECK_TEXT,
            check_images=resolved.CONTENT_SAFETY_CHECK_IMAGES,
            fail_mode=resolved.CONTENT_SAFETY_FAIL_MODE,
            media_fail_mode=resolved.CONTENT_SAFETY_MEDIA_FAIL_MODE,
            timeout_seconds=resolved.CONTENT_SAFETY_TIMEOUT_SECONDS,
        )
    else:
        container.content_safety = NoopContentSafety()
    openai_gateway.attach_safety(container.content_safety)
    container.media_service.content_safety = container.content_safety
    container.media_service.ai_routing = container.ai_routing_service


def _wire_wave3_authoring(
    container: Container,
    resolved: Settings,
    database: PostgresDatabase,
) -> None:
    from backend.adapters.character_voice_store import PostgresCharacterVoiceStore
    from backend.services.beat_sheet_service import BeatSheetService
    from backend.services.character_voice_service import CharacterVoiceService

    container.character_voice_store = PostgresCharacterVoiceStore(database.session_factory)
    container.context_service.character_voices = container.character_voice_store
    container.character_voice_service = CharacterVoiceService(
        store=container.character_voice_store,
        reader=container.canon_repository,
        journal=container.journal,
        studio=container.studio_service,
        studio_store=container.studio_store,
        sources=container.source_service,
        comments=container.comment_store,
        story_time=container.story_time_service,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        controls=container.assistant_settings,
        previews=container.studio_service.previews,
        tenancy=container.tenancy_service,
        model=resolved.AI_MODEL,
        local_mode=not resolved.is_hosted,
    )
    container.beat_sheet_service = BeatSheetService(
        store=container.character_voice_store,
        reader=container.canon_repository,
        journal=container.journal,
        context=container.context_service,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        controls=container.assistant_settings,
        previews=container.studio_service.previews,
        tenancy=container.tenancy_service,
        model=resolved.AI_MODEL,
        local_mode=not resolved.is_hosted,
    )
    container.studio_service.character_voices = container.character_voice_service
    container.studio_service.beat_sheets = container.beat_sheet_service
    container.archive_service.character_voice_store = container.character_voice_store
    from backend.adapters.beta_reader_store import PostgresBetaReaderStore
    from backend.services.beta_reader_service import BetaReaderService
    from backend.services.pacing_service import PacingService
    from backend.services.revision_inbox import RevisionInboxService

    container.revision_inbox_service = RevisionInboxService(
        reader=container.canon_repository,
        journal=container.journal,
        studio_store=container.studio_store,
        sources=container.source_service,
        comment_store=container.comment_store,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    container.pacing_service = PacingService(
        reader=container.canon_repository,
        journal=container.journal,
        studio_store=container.studio_store,
        sources=container.source_service,
        comment_store=container.comment_store,
        scene_summaries=container.scene_summaries,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        controls=container.assistant_settings,
        previews=container.studio_service.previews,
        tenancy=container.tenancy_service,
        model=resolved.AI_MODEL,
        local_mode=not resolved.is_hosted,
    )
    container.beta_reader_store = PostgresBetaReaderStore(database.session_factory)
    container.beta_reader_service = BetaReaderService(
        store=container.beta_reader_store,
        reader=container.canon_repository,
        journal=container.journal,
        studio_store=container.studio_store,
        sources=container.source_service,
        runner=container.job_runner,
        ai=container.ai,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        controls=container.assistant_settings,
        previews=container.studio_service.previews,
        tenancy=container.tenancy_service,
        model=resolved.AI_MODEL,
        local_mode=not resolved.is_hosted,
    )
    container.beta_reader_service.register_jobs()
    from backend.services.manuscript_service import ManuscriptService

    container.manuscript_service = ManuscriptService(
        reader=container.canon_repository,
        journal=container.journal,
        studio_store=container.studio_store,
        sources=container.source_service,
        tenancy=container.tenancy_service,
        local_mode=not resolved.is_hosted,
    )
    from backend.adapters.world_open_data import HttpWorldOpenDataAdapter
    from backend.adapters.world_research_store import PostgresWorldResearchStore
    from backend.services.world_research_service import WorldResearchService

    container.world_open_data = HttpWorldOpenDataAdapter()
    container.world_research_store = PostgresWorldResearchStore(database.session_factory)
    container.world_research_service = WorldResearchService(
        store=container.world_research_store,
        open_data=container.world_open_data,
        research=container.research_service,
        reader=container.canon_repository,
        journal=container.journal,
        mutations=container.mutation_service,
        runner=container.job_runner,
        ai=container.ai,
        story_time=container.story_time_service,
        visuals=container.visual_service,
        studio_store=container.studio_store,
        sources=container.source_service,
        settings=resolved,
        credentials=container.credential_service,
        usage=container.usage_service,
        controls=container.assistant_settings,
        previews=container.studio_service.previews,
        tenancy=container.tenancy_service,
        model=resolved.AI_MODEL,
        local_mode=not resolved.is_hosted,
    )
    container.world_research_service.register_jobs()
    container.archive_service.world_research_store = container.world_research_store


def build_container(settings: Settings | None = None) -> Container:
    resolved = settings or default_settings
    container, manager, database, openai_gateway, identity_provider = _build_core_container(
        resolved
    )
    purger = _wire_identity_and_credentials(
        container, resolved, database, openai_gateway, identity_provider
    )
    _wire_canon_and_story_services(container, resolved, manager, database, purger)
    _wire_studio_and_projections(container, resolved, database, openai_gateway)
    _wire_media_and_workflows(container, resolved, database)
    _wire_archives_and_search(container, resolved, database)
    _wire_gpu_and_ai_routing(container, resolved, database, openai_gateway, purger)
    _wire_wave3_authoring(container, resolved, database)
    return container

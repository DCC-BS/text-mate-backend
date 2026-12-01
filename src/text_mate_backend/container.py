from dcc_backend_common.usage_tracking import UsageTrackingService
from dependency_injector import containers, providers

from text_mate_backend.services.actions.quick_action_service import QuickActionService
from text_mate_backend.services.advisor import AdvisorService
from text_mate_backend.services.azure_service import AzureService
from text_mate_backend.services.document_conversion_service import DocumentConversionService
from text_mate_backend.services.fix_service import FixService
from text_mate_backend.services.simplify_service import SimplifyService
from text_mate_backend.services.text_analysis_service import TextAnalysisService
from text_mate_backend.services.transcription_service import TranscriptionService
from text_mate_backend.services.user_actions_service import UserActionService
from text_mate_backend.utils.auth import AuthSchema, create_auth_scheme
from text_mate_backend.utils.auth_settings import AuthSettings
from text_mate_backend.utils.configuration import Configuration


class Container(containers.DeclarativeContainer):
    config: providers.Object[Configuration] = providers.Object(Configuration.from_env())
    auth_settings: providers.Singleton[AuthSettings] = providers.Singleton(AuthSettings, config=config)

    usage_tracking_service: providers.Singleton[UsageTrackingService] = providers.Singleton(
        UsageTrackingService,
        hmac_secret=config.provided.hmac_secret,
    )

    advisor_service: providers.Singleton[AdvisorService] = providers.Singleton(
        AdvisorService,
        config=config,
    )

    fix_service: providers.Singleton[FixService] = providers.Singleton(
        FixService,
        config=config,
    )

    document_conversion_service: providers.Singleton[DocumentConversionService] = providers.Singleton(
        DocumentConversionService, config=config
    )

    user_actions_service: providers.Singleton[UserActionService] = providers.Singleton(UserActionService, config=config)

    quick_action_service: providers.Singleton[QuickActionService] = providers.Singleton(
        QuickActionService, user_action_service=user_actions_service, config=config
    )

    text_analysis_service: providers.Singleton[TextAnalysisService] = providers.Singleton(TextAnalysisService)

    transcription_service: providers.Singleton[TranscriptionService] = providers.Singleton(
        TranscriptionService,
        config=config,
    )

    # Shares the one TextAnalysisService so the readability thread pool stays bounded
    # process-wide and the per-text score cache is warm across endpoints.
    simplify_service: providers.Singleton[SimplifyService] = providers.Singleton(
        SimplifyService,
        config=config,
        text_analysis_service=text_analysis_service,
    )

    azure_service: providers.Singleton[AzureService] = providers.Singleton(AzureService, auth_settings=auth_settings)

    auth_scheme: providers.Singleton[AuthSchema] = providers.Singleton(
        create_auth_scheme, azure_scheme=azure_service.provided.azure_scheme, disable_auth=config.provided.disable_auth
    )

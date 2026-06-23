from __future__ import annotations

from pathlib import Path

from aws_cdk import (
    ArnFormat,
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
)
from aws_cdk import (
    aws_apigateway as apigw,
)
from aws_cdk import (
    aws_cloudwatch as cloudwatch,
)
from aws_cdk import (
    aws_dynamodb as dynamodb,
)
from aws_cdk import (
    aws_iam as iam,
)
from aws_cdk import (
    aws_lambda as lambda_,
)
from aws_cdk import (
    aws_lambda_event_sources as lambda_event_sources,
)
from aws_cdk import (
    aws_logs as logs,
)
from aws_cdk import (
    aws_secretsmanager as secretsmanager,
)
from aws_cdk import (
    aws_sqs as sqs,
)
from constructs import Construct


class WhatsappMultiAgentStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        project_root = Path(__file__).resolve().parents[1]
        source_path = project_root / "src"
        webhook_function_name = "whatsapp-chatbot-webhook"
        orchestrator_function_name = "whatsapp-chatbot-orchestrator"
        session_timeout_function_name = "whatsapp-chatbot-session-timeout"
        orchestrator_lambda_arn = self.format_arn(
            service="lambda",
            resource="function",
            resource_name=orchestrator_function_name,
            arn_format=ArnFormat.COLON_RESOURCE_NAME,
        )
        session_timeout_lambda_arn = self.format_arn(
            service="lambda",
            resource="function",
            resource_name=session_timeout_function_name,
            arn_format=ArnFormat.COLON_RESOURCE_NAME,
        )

        twilio_account_sid_secret = secretsmanager.Secret(
            self,
            "TwilioAccountSidSecret",
            secret_name="whatsapp-chatbot/twilio-account-sid",
            description="Twilio Account SID used to send WhatsApp messages.",
        )
        twilio_auth_token_secret = secretsmanager.Secret(
            self,
            "TwilioAuthTokenSecret",
            secret_name="whatsapp-chatbot/twilio-auth-token",
            description="Twilio Auth Token used for REST API calls and webhook signatures.",
        )

        context_table = dynamodb.Table(
            self,
            "ConversationContextTable",
            partition_key=dynamodb.Attribute(
                name="user_phone", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(
                name="conversation_id", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=RemovalPolicy.RETAIN,
        )
        agent_config_table = dynamodb.Table(
            self,
            "AgentConfigTable",
            partition_key=dynamodb.Attribute(name="agent_id", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(
                name="agent_version_key", type=dynamodb.AttributeType.STRING
            ),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            removal_policy=RemovalPolicy.RETAIN,
        )
        turns_table = dynamodb.Table(
            self,
            "ConversationTurnsTable",
            partition_key=dynamodb.Attribute(
                name="conversation_id", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(name="turn_id", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=RemovalPolicy.RETAIN,
        )
        message_buffer_table = dynamodb.Table(
            self,
            "IncomingMessageBufferTable",
            partition_key=dynamodb.Attribute(
                name="conversation_id", type=dynamodb.AttributeType.STRING
            ),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            time_to_live_attribute="ttl",
            removal_policy=RemovalPolicy.RETAIN,
        )

        dlq = sqs.Queue(
            self,
            "IncomingMessagesDlq",
            retention_period=Duration.days(14),
        )
        incoming_queue = sqs.Queue(
            self,
            "IncomingMessagesQueue",
            visibility_timeout=Duration.seconds(180),
            retention_period=Duration.days(1),
            dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=3, queue=dlq),
        )

        common_env = {
            "CONVERSATION_CONTEXT_TABLE": context_table.table_name,
            "AGENT_CONFIG_TABLE": agent_config_table.table_name,
            "CONVERSATION_TURNS_TABLE": turns_table.table_name,
            "INCOMING_MESSAGE_BUFFER_TABLE": message_buffer_table.table_name,
            "TWILIO_ACCOUNT_SID_SECRET_NAME": twilio_account_sid_secret.secret_name,
            "TWILIO_AUTH_TOKEN_SECRET_NAME": twilio_auth_token_secret.secret_name,
            "CLASSIFIER_MODEL_ID": "us.anthropic.claude-haiku-4-5-20251001-v1:0",
            "SCHEDULER_GROUP_NAME": "default",
            "SESSION_TIMEOUT_MINUTES": "30",
            "MESSAGE_BUFFER_SECONDS": "2",
        }

        webhook_log_group = logs.LogGroup(
            self,
            "WebhookLambdaLogGroup",
            log_group_name=f"/aws/lambda/{webhook_function_name}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.RETAIN,
        )
        orchestrator_log_group = logs.LogGroup(
            self,
            "OrchestratorLambdaLogGroup",
            log_group_name=f"/aws/lambda/{orchestrator_function_name}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.RETAIN,
        )
        session_timeout_log_group = logs.LogGroup(
            self,
            "SessionTimeoutLambdaLogGroup",
            log_group_name=f"/aws/lambda/{session_timeout_function_name}",
            retention=logs.RetentionDays.ONE_MONTH,
            removal_policy=RemovalPolicy.RETAIN,
        )

        webhook_lambda = lambda_.Function(
            self,
            "WebhookLambda",
            function_name=webhook_function_name,
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="whatsapp_bot.webhook.handler",
            code=lambda_.Code.from_asset(str(source_path)),
            timeout=Duration.seconds(10),
            memory_size=128,
            environment={**common_env, "INCOMING_QUEUE_URL": incoming_queue.queue_url},
        )

        session_timeout_lambda = lambda_.Function(
            self,
            "SessionTimeoutLambda",
            function_name=session_timeout_function_name,
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="whatsapp_bot.session_timeout.handler",
            code=lambda_.Code.from_asset(str(source_path)),
            timeout=Duration.seconds(15),
            memory_size=128,
            environment=common_env,
        )

        scheduler_role = iam.Role(
            self,
            "EventBridgeSchedulerRole",
            assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"),
        )
        scheduler_role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[session_timeout_lambda_arn, orchestrator_lambda_arn],
            )
        )

        orchestrator_lambda = lambda_.Function(
            self,
            "OrchestratorLambda",
            function_name=orchestrator_function_name,
            runtime=lambda_.Runtime.PYTHON_3_11,
            handler="whatsapp_bot.orchestrator.handler",
            code=lambda_.Code.from_asset(str(source_path)),
            timeout=Duration.seconds(30),
            memory_size=256,
            environment={
                **common_env,
                "INCOMING_QUEUE_URL": incoming_queue.queue_url,
                "SCHEDULER_ROLE_ARN": scheduler_role.role_arn,
                "SESSION_TIMEOUT_LAMBDA_ARN": session_timeout_lambda_arn,
                "ORCHESTRATOR_LAMBDA_ARN": orchestrator_lambda_arn,
            },
        )

        incoming_queue.grant_send_messages(webhook_lambda)
        incoming_queue.grant_send_messages(orchestrator_lambda)
        incoming_queue.grant_consume_messages(orchestrator_lambda)
        orchestrator_lambda.add_event_source(
            lambda_event_sources.SqsEventSource(incoming_queue, batch_size=1)
        )

        for fn in [orchestrator_lambda, session_timeout_lambda]:
            context_table.grant_read_write_data(fn)
            turns_table.grant_read_write_data(fn)
        message_buffer_table.grant_read_write_data(orchestrator_lambda)
        agent_config_table.grant_read_data(orchestrator_lambda)

        twilio_account_sid_secret.grant_read(orchestrator_lambda)
        twilio_account_sid_secret.grant_read(session_timeout_lambda)
        twilio_auth_token_secret.grant_read(webhook_lambda)
        twilio_auth_token_secret.grant_read(orchestrator_lambda)
        twilio_auth_token_secret.grant_read(session_timeout_lambda)

        orchestrator_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=["*"],
            )
        )
        orchestrator_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock-agent:GetPrompt", "bedrock:GetPrompt"],
                resources=["*"],
            )
        )
        orchestrator_lambda.add_to_role_policy(
            iam.PolicyStatement(
                actions=["scheduler:CreateSchedule", "scheduler:UpdateSchedule"],
                resources=["*"],
            )
        )
        scheduler_role.grant_pass_role(orchestrator_lambda)

        api = apigw.RestApi(
            self,
            "WebhookApi",
            rest_api_name="whatsapp-multi-agent-chatbot-webhook",
            deploy_options=apigw.StageOptions(stage_name="prod"),
        )
        webhook_resource = api.root.add_resource("webhook")
        webhook_integration = apigw.LambdaIntegration(webhook_lambda, proxy=True)
        webhook_resource.add_method("GET", webhook_integration)
        webhook_resource.add_method("POST", webhook_integration)

        self._create_alarms(
            incoming_queue,
            dlq,
            webhook_lambda,
            orchestrator_lambda,
            session_timeout_lambda,
            webhook_log_group,
            orchestrator_log_group,
            session_timeout_log_group,
        )

        CfnOutput(self, "WebhookCallbackUrl", value=f"{api.url}webhook")
        CfnOutput(
            self,
            "TwilioAccountSidSecretName",
            value=twilio_account_sid_secret.secret_name,
        )
        CfnOutput(
            self,
            "TwilioAuthTokenSecretName",
            value=twilio_auth_token_secret.secret_name,
        )
        CfnOutput(self, "AgentConfigTableName", value=agent_config_table.table_name)
        CfnOutput(self, "ConversationContextTableName", value=context_table.table_name)
        CfnOutput(
            self,
            "IncomingMessageBufferTableName",
            value=message_buffer_table.table_name,
        )

    def _create_alarms(
        self,
        incoming_queue: sqs.Queue,
        dlq: sqs.Queue,
        webhook_lambda: lambda_.Function,
        orchestrator_lambda: lambda_.Function,
        session_timeout_lambda: lambda_.Function,
        webhook_log_group: logs.ILogGroup,
        orchestrator_log_group: logs.ILogGroup,
        session_timeout_log_group: logs.ILogGroup,
    ) -> None:
        cloudwatch.Alarm(
            self,
            "IncomingMessagesNotVisibleAlarm",
            metric=incoming_queue.metric_approximate_number_of_messages_not_visible(),
            threshold=100,
            evaluation_periods=1,
        )
        cloudwatch.Alarm(
            self,
            "DlqMessagesAlarm",
            metric=dlq.metric_approximate_number_of_messages_visible(),
            threshold=1,
            evaluation_periods=1,
        )
        cloudwatch.Alarm(
            self,
            "OrchestratorDurationAlarm",
            metric=orchestrator_lambda.metric_duration(),
            threshold=25_000,
            evaluation_periods=2,
        )
        signature_invalid_metric = logs.MetricFilter(
            self,
            "WebhookTwilioSignatureInvalidMetricFilter",
            log_group=webhook_log_group,
            metric_namespace="WhatsappChatbot",
            metric_name="TwilioSignatureInvalid",
            filter_pattern=logs.FilterPattern.literal("webhook_twilio_signature_invalid"),
            metric_value="1",
        )
        cloudwatch.Alarm(
            self,
            "WebhookTwilioSignatureInvalidAlarm",
            metric=signature_invalid_metric.metric(statistic="Sum"),
            threshold=1,
            evaluation_periods=1,
        )
        twilio_failure_log_groups = [
            orchestrator_log_group,
            session_timeout_log_group,
        ]
        for index, log_group in enumerate(twilio_failure_log_groups):
            logs.MetricFilter(
                self,
                f"TwilioApiFailureMetricFilter{index}",
                log_group=log_group,
                metric_namespace="WhatsappChatbot",
                metric_name="TwilioApiFailures",
                filter_pattern=logs.FilterPattern.literal("twilio_api_send_failed"),
                metric_value="1",
            )
        cloudwatch.Alarm(
            self,
            "TwilioApiFailuresAlarm",
            metric=cloudwatch.Metric(
                namespace="WhatsappChatbot",
                metric_name="TwilioApiFailures",
                statistic="Sum",
            ),
            threshold=1,
            evaluation_periods=1,
        )
        for fn in [webhook_lambda, orchestrator_lambda, session_timeout_lambda]:
            cloudwatch.Alarm(
                self,
                f"{fn.node.id}ErrorsAlarm",
                metric=fn.metric_errors(),
                threshold=1,
                evaluation_periods=1,
            )

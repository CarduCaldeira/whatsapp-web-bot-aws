#!/usr/bin/env python3
from aws_cdk import App, Environment
from whatsapp_stack import WhatsappMultiAgentStack

app = App()

WhatsappMultiAgentStack(
    app,
    "WhatsappMultiAgentChatbotStack",
    env=Environment(
        account=app.node.try_get_context("account"),
        region=app.node.try_get_context("region"),
    ),
)

app.synth()


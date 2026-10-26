"""PPMA connector for Feishu/Lark (``feishu``), PPMA#1524.

Reads the text messages of the chats the app belongs to, and sends one approved plain-text
message at a time into a chat it has observed. Runs as a standalone app on the App SDK
(``ppma_bridge.sdk``): the SDK owns the manifest, the command stream, the policy (a ``send`` is
always asked), at-most-once handling and the durable outcome; ``connector.py`` owns what is
Feishu's. Imports only ``ppma_contracts`` and the App SDK.

The app's own messages are never reported as facts — an echo is PPMA's output seen again — and a
send whose answer was lost is decided from the chat's history, never by sending it twice.
"""

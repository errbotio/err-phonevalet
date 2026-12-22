import importlib.metadata
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import errbot.core_plugins
import pytest
from errbot.utils import entry_point_plugins, find_roots

from phonevalet.phonevalet import parse_webhook_params

pytest_plugins = ["errbot.backends.test"]

SAMPLE_CONFIG = {
    "ERR_SERVER_BASE_URL": "https://bot.example.com:3141/",
    "ACCOUNT_SID": "test-account-sid",
    "AUTH_TOKEN": "test-auth-token",
}


class TestPackaging:
    def test_entry_point_registered(self):
        eps = importlib.metadata.entry_points(group="errbot.plugins")
        names = [ep.name for ep in eps]
        assert "phonevalet" in names

        ep = next(ep for ep in eps if ep.name == "phonevalet")
        plugin_cls = ep.load()
        assert plugin_cls.__name__ == "PhoneValet"

    def test_entry_point_discovers_plug_file(self):
        paths = entry_point_plugins("errbot.plugins")
        plug_files = [Path(p) / "phonevalet.plug" for p in paths if (Path(p) / "phonevalet.plug").exists()]
        assert plug_files, "Expected phonevalet.plug to be discoverable via errbot.plugins entry point"

    def test_repo_root_discovers_plug_file(self):
        repo_root = Path(__file__).resolve().parent.parent
        roots = find_roots(str(repo_root))
        expected = str(repo_root / "src" / "phonevalet")
        assert expected in roots


class TestHelpers:
    def test_parse_webhook_params_dict(self):
        assert parse_webhook_params({"Called": "+15550199", "Caller": "+15550100"}) == {
            "Called": "+15550199",
            "Caller": "+15550100",
        }

    def test_parse_webhook_params_values_multidict(self):
        class FakeMultiDict(dict):
            def to_dict(self):
                return dict(self)

        req = SimpleNamespace(values=FakeMultiDict(Called="+15550199", CallSid="CA123"))
        assert parse_webhook_params(req) == {"Called": "+15550199", "CallSid": "CA123"}

    def test_parse_webhook_params_json(self):
        req = SimpleNamespace(values={}, get_json=lambda silent=True: {"CallStatus": "completed"})
        assert parse_webhook_params(req) == {"CallStatus": "completed"}

    def test_parse_webhook_params_form_fallback(self):
        req = SimpleNamespace(values={}, get_json=lambda silent=True: None, form={"Body": "Hello"})
        assert parse_webhook_params(req) == {"Body": "Hello"}

    def test_parse_webhook_params_empty(self):
        assert parse_webhook_params(None) == {}


class TestPhoneValetPlugin:
    def _plugin_and_module(self, testbot):
        plugin = testbot.bot.plugin_manager.plugins["PhoneValet"]
        return plugin, sys.modules[plugin.__class__.__module__]

    def _configure_plugin(self, testbot):
        plugin, mod = self._plugin_and_module(testbot)
        mock_client = MagicMock()
        with patch.object(mod, "Client", return_value=mock_client) as mock_client_cls:
            plugin.deactivate()
            plugin.configure(dict(SAMPLE_CONFIG))
            plugin.activate()
        return plugin, mock_client, mock_client_cls

    def test_plugin_loads_and_shows_in_status(self, testbot):
        testbot.push_message("!status plugins")
        assert "PhoneValet" in testbot.pop_message()

    def test_webhook_routes_registered(self, testbot):
        rules = {rule.rule for rule in errbot.core_plugins.flask_app.url_map.iter_rules()}
        assert "/next_action/<string:contact>" in rules
        assert "/call_hangup/<string:contact>" in rules
        assert "/incoming_call" in rules
        assert "/incoming_sms" in rules
        assert "/incoming_vm/<string:contact>" in rules

    def test_activate_with_config_initializes_twilio_client(self, testbot):
        plugin, mock_client, mock_client_cls = self._configure_plugin(testbot)
        mock_client_cls.assert_called_once_with(SAMPLE_CONFIG["ACCOUNT_SID"], SAMPLE_CONFIG["AUTH_TOKEN"])
        assert plugin.client is mock_client

    @pytest.mark.parametrize(
        "cmd",
        [
            "!say to bob Hello",
            "!sms to bob Hello",
            "!vm",
            "!msg Busy now",
            "!fw bob",
        ],
    )
    def test_commands_require_configuration(self, testbot, cmd):
        testbot.push_message(cmd)
        assert "PhoneValet is not configured yet." in testbot.pop_message()

    def test_get_current_contact_prefers_nick(self, testbot):
        plugin, _ = self._plugin_and_module(testbot)
        msg_with_nick = SimpleNamespace(frm=SimpleNamespace(nick="alice", person="alice@example.com"))
        msg_without_nick = SimpleNamespace(frm=SimpleNamespace(nick=None, person="bob@example.com"))
        assert plugin.get_current_contact(msg_with_nick) == "alice"
        assert plugin.get_current_contact(msg_without_nick) == "bob"

    def test_contact_management_commands(self, testbot):
        testbot.push_message("!contacts")
        assert "No contacts registered." in testbot.pop_message()

        testbot.push_message("!add contact alice")
        assert "The syntax is !add contact NAME REAL_NUMBER [TWILIO_NUMBER]" in testbot.pop_message()

        testbot.push_message("!add contact gbin +15550101 +15550199")
        assert "Contact gbin added" in testbot.pop_message()

        testbot.push_message("!add contact bob +15550102")
        assert "Contact bob added" in testbot.pop_message()

        testbot.push_message("!contacts")
        contacts_output = testbot.pop_message()
        assert "gbin -> re:+15550101 tw:+15550199" in contacts_output
        assert "bob -> re:+15550102 tw:None" in contacts_output

        testbot.push_message("!del contact")
        assert "The syntax is !del contact NAME" in testbot.pop_message()

        testbot.push_message("!del contact nobody")
        assert "Contact nobody not found" in testbot.pop_message()

        testbot.push_message("!del contact bob")
        assert "Contact bob deleted" in testbot.pop_message()

        testbot.push_message("!contacts")
        contacts_output = testbot.pop_message()
        assert "gbin -> re:+15550101 tw:+15550199" in contacts_output
        assert "bob" not in contacts_output

    def test_say_to_command_and_validation(self, testbot):
        plugin, mock_client, _ = self._configure_plugin(testbot)

        testbot.push_message("!say to")
        assert "The syntax is !say to CONTACT MESSAGE" in testbot.pop_message()

        testbot.push_message("!add contact bob +15550102")
        testbot.pop_message()

        testbot.push_message("!say to unknown Hi there")
        assert "Unknown contact: unknown" in testbot.pop_message()

        testbot.push_message("!say to bob Hi there")
        assert "No Twilio number configured for contact: gbin" in testbot.pop_message()

        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()

        testbot.push_message("!say to bob Don't forget the milk!")
        assert "Valet: I am calling bob (+15550102)..." in testbot.pop_message()

        mock_client.calls.create.assert_called_once_with(
            to="+15550102",
            from_="+15550199",
            url="https://bot.example.com:3141/next_action/bob/",
            status_callback="https://bot.example.com:3141/call_hangup/bob/",
            machine_detection="Enable",
        )
        action_name, response = plugin.next_action["bob"]
        assert action_name == "bob has picked up"
        assert "<Say>Don't forget the milk!</Say>" in str(response)

    def test_sms_to_command_and_validation(self, testbot):
        _, mock_client, _ = self._configure_plugin(testbot)

        testbot.push_message("!sms to")
        assert "The syntax is !sms to CONTACT MESSAGE" in testbot.pop_message()

        testbot.push_message("!add contact bob +15550102")
        testbot.pop_message()

        testbot.push_message("!sms to unknown Hey")
        assert "Unknown contact: unknown" in testbot.pop_message()

        testbot.push_message("!sms to bob Hey")
        assert "No Twilio number configured for contact: gbin" in testbot.pop_message()

        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()

        testbot.push_message("!sms to bob Hey, how are you?")
        assert "Valet: I sent the message to bob (+15550102)..." in testbot.pop_message()

        mock_client.messages.create.assert_called_once_with(
            to="+15550102",
            from_="+15550199",
            body="Hey, how are you?",
        )

    def test_incoming_call_webhook_known_and_unknown_number(self, testbot):
        plugin, _, _ = self._configure_plugin(testbot)
        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()

        client = errbot.core_plugins.flask_app.test_client()
        response = client.post(
            "/incoming_call/",
            data={"Called": "+15550199", "Caller": "+15550999", "CallSid": "CA111"},
        )
        assert response.status_code == 200
        assert response.mimetype == "text/xml"
        body = response.get_data(as_text=True)
        assert "<Say>Please wait a moment while we try to contact gbin</Say>" in body
        assert '<Pause length="10" />' in body
        assert "<Dial>+15550101</Dial>" in body
        assert plugin.pending_calls["gbin"]["CallSid"] == "CA111"

        notification = testbot.pop_message()
        assert "@gbin +15550999 is calling you..." in notification
        assert "!vm" in notification
        assert "!msg" in notification
        assert "!fw" in notification

        with patch.object(plugin, "send") as mock_send:
            unknown_resp = client.post(
                "/incoming_call/",
                data={"Called": "+15559999", "Caller": "+15550999", "CallSid": "CA222"},
            )
        assert unknown_resp.status_code == 200
        assert unknown_resp.mimetype == "text/xml"
        assert "<Response />" in unknown_resp.get_data(as_text=True)
        mock_send.assert_not_called()

    def test_vm_msg_and_fw_commands_for_pending_call(self, testbot):
        plugin, mock_client, _ = self._configure_plugin(testbot)
        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()
        testbot.push_message("!add contact bob +15550102")
        testbot.pop_message()

        # Without a pending call
        testbot.push_message("!vm")
        assert "No pending incoming call found." in testbot.pop_message()
        testbot.push_message("!msg")
        assert "The syntax is !msg MESSAGE" in testbot.pop_message()
        testbot.push_message("!fw")
        assert "The syntax is !fw NAME" in testbot.pop_message()
        testbot.push_message("!fw bob")
        assert "No pending incoming call found." in testbot.pop_message()

        # Simulate incoming call
        plugin.pending_calls["gbin"] = {"CallSid": "CA12345", "Caller": "+15550999"}

        # !vm
        testbot.push_message("!vm")
        assert "Valet: Notifying your caller." in testbot.pop_message()
        mock_client.calls.assert_called_with("CA12345")
        mock_client.calls.return_value.update.assert_called_with(url="https://bot.example.com:3141/next_action/gbin/")
        action_name, twiml = plugin.next_action["gbin"]
        assert action_name == "gbin your caller is being asked to leave a message..."
        xml = str(twiml)
        assert "Sorry. I am not available. Please leave a message." in xml
        assert 'transcribe="true"' in xml
        assert 'transcribeCallback="https://bot.example.com:3141/incoming_vm/gbin/"' in xml

        # !msg
        testbot.push_message("!msg I am busy at the office.")
        assert "Valet: Notifying your caller." in testbot.pop_message()
        action_name, twiml = plugin.next_action["gbin"]
        assert action_name == "gbin your caller is listening to your message"
        assert "<Say>I am busy at the office.</Say>" in str(twiml)

        # !fw unknown contact
        testbot.push_message("!fw nobody")
        assert "Unknown contact: nobody" in testbot.pop_message()

        # !fw valid contact (also verify list-wrapped CallSid compatibility)
        plugin.pending_calls["gbin"] = {"CallSid": ["CA99999"], "Caller": "+15550999"}
        testbot.push_message("!fw bob")
        assert "Valet: trying to forward your call" in testbot.pop_message()
        mock_client.calls.assert_called_with("CA99999")
        action_name, twiml = plugin.next_action["gbin"]
        assert action_name == "gbin your incoming call is forwarded to bob (+15550102)"
        assert "<Dial>+15550102</Dial>" in str(twiml)

    def test_next_action_and_call_hangup_webhooks(self, testbot):
        plugin, _, _ = self._configure_plugin(testbot)
        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()
        testbot.push_message("!add contact bob +15550102")
        testbot.pop_message()
        testbot.push_message("!say to bob Dinner is ready")
        testbot.pop_message()

        client = errbot.core_plugins.flask_app.test_client()

        # Active call retrieves stored TwiML
        resp = client.post("/next_action/bob/", data={"CallStatus": "in-progress"})
        assert resp.status_code == 200
        assert resp.mimetype == "text/xml"
        assert "<Say>Dinner is ready</Say>" in resp.get_data(as_text=True)
        assert "Valet: bob has picked up..." in testbot.pop_message()

        # Completed call notifies hangup
        resp_done = client.post("/next_action/bob/", data={"CallStatus": "completed"})
        assert resp_done.status_code == 200
        assert resp_done.mimetype == "text/xml"
        assert "<Response />" in resp_done.get_data(as_text=True)
        assert "Valet: bob hanged up" in testbot.pop_message()

        # Missing contact action returns empty TwiML
        resp_missing = client.post("/next_action/nobody/", data={"CallStatus": "in-progress"})
        assert resp_missing.status_code == 200
        assert resp_missing.mimetype == "text/xml"
        assert "<Response />" in resp_missing.get_data(as_text=True)

        # Call hangup status callback
        resp_hangup = client.post("/call_hangup/bob/", data={"CallStatus": "completed"})
        assert resp_hangup.status_code == 200
        assert resp_hangup.get_data(as_text=True) == "OK"
        assert "Valet: bob's call has ended." in testbot.pop_message()

    def test_incoming_sms_and_vm_webhooks(self, testbot):
        testbot.push_message("!add contact gbin +15550101 +15550199")
        testbot.pop_message()

        client = errbot.core_plugins.flask_app.test_client()

        sms_resp = client.post(
            "/incoming_sms/",
            data={"To": "+15550199", "From": "+15550888", "Body": "See you at 5!"},
        )
        assert sms_resp.status_code == 200
        assert sms_resp.mimetype == "text/xml"
        assert "<Response />" in sms_resp.get_data(as_text=True)
        sms_msg = testbot.pop_message()
        assert "@gbin +15550888 is sending you an SMS" in sms_msg
        assert "See you at 5!" in sms_msg

        vm_resp = client.post(
            "/incoming_vm/gbin/",
            data={
                "From": "+15550888",
                "TranscriptionText": "Please call me back",
                "RecordingUrl": "https://api.twilio.com/recordings/RE123",
            },
        )
        assert vm_resp.status_code == 200
        assert vm_resp.get_data(as_text=True) == "OK"
        vm_msg = testbot.pop_message()
        assert "@gbin +15550888 has left a message" in vm_msg
        assert "Please call me back" in vm_msg
        assert "https://api.twilio.com/recordings/RE123" in vm_msg

    def test_notify_room_handles_tuple_and_empty_chatroom_presence(self, testbot):
        plugin, _ = self._plugin_and_module(testbot)

        testbot.bot.bot_config.CHATROOM_PRESENCE = (("secretroom", "hunter2"),)
        with patch.object(plugin, "send") as mock_send:
            result = plugin.call_hangup({}, contact="bob")
        assert result == "OK"
        mock_send.assert_called_once()
        target_room, sent_msg = mock_send.call_args[0]
        assert str(target_room) == "secretroom"
        assert "Valet: bob's call has ended." in sent_msg

        testbot.bot.bot_config.CHATROOM_PRESENCE = ()
        with patch.object(plugin, "send") as mock_send:
            result = plugin.call_hangup({}, contact="bob")
        assert result == "OK"
        mock_send.assert_not_called()

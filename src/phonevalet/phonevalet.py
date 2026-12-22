from collections.abc import Mapping
from typing import Any

from errbot import BotPlugin, botcmd, webhook
from twilio.rest import Client
from twilio.twiml.messaging_response import MessagingResponse
from twilio.twiml.voice_response import VoiceResponse

TWIML_HEADERS = {"Content-Type": "text/xml; charset=utf-8"}


def twiml_response(response: VoiceResponse | MessagingResponse) -> tuple[str, int, dict[str, str]]:
    """Build a Flask response tuple with the XML content type required by Twilio."""
    return str(response), 200, TWIML_HEADERS


def parse_webhook_params(incoming: Any) -> dict[str, Any]:
    """Extract webhook parameters from a Flask request or mapping."""
    if isinstance(incoming, Mapping):
        return dict(incoming)

    values = getattr(incoming, "values", None)
    if values is not None and len(values) > 0:
        return values.to_dict() if hasattr(values, "to_dict") else dict(values)

    get_json = getattr(incoming, "get_json", None)
    if callable(get_json):
        data = get_json(silent=True)
        if isinstance(data, dict):
            return data

    form = getattr(incoming, "form", None)
    if form:
        return form.to_dict() if hasattr(form, "to_dict") else dict(form)

    return {}


class PhoneValet(BotPlugin):
    """Manage phone calls and SMS by chatting via Twilio."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client: Client | None = None
        self.next_action: dict[str, tuple[str, VoiceResponse]] = {}
        self.pending_calls: dict[str, dict[str, Any]] = {}

    def get_configuration_template(self):
        return {
            "ERR_SERVER_BASE_URL": "http://server.domain.tld:3141",
            "ACCOUNT_SID": "ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
            "AUTH_TOKEN": "your-auth-token",
        }

    def activate(self):
        super().activate()
        if self.config:
            self.client = Client(self.config["ACCOUNT_SID"], self.config["AUTH_TOKEN"])
        else:
            self.client = None
            self.log.info("PhoneValet is not configured yet.")

    def deactivate(self):
        self.client = None
        super().deactivate()

    def _ensure_configured(self) -> str | None:
        if not self.config or self.client is None:
            return "PhoneValet is not configured yet."
        return None

    def _base_url(self) -> str:
        return self.config["ERR_SERVER_BASE_URL"].rstrip("/")

    def _get_target_room(self):
        presence = getattr(self.bot_config, "CHATROOM_PRESENCE", None) or ()
        if not presence:
            return None
        room = presence[0]
        if isinstance(room, (tuple, list)):
            room = room[0]
        return self.query_room(room)

    def _notify_room(self, message: str) -> bool:
        room = self._get_target_room()
        if room is None:
            self.log.warning("CHATROOM_PRESENCE is empty; cannot send notification: %s", message)
            return False
        self.send(room, message)
        return True

    def get_current_contact(self, mess) -> str:
        frm = mess.frm
        nick = getattr(frm, "nick", None)
        if nick:
            return nick
        person = getattr(frm, "person", None) or str(frm)
        return person.split("@", 1)[0]

    @botcmd(split_args_with=" ")
    def say_to(self, mess, args):
        """Call the specified contact, read your message, and track the call.

        ex: !say to gbin Don't forget the milk !
        """
        error = self._ensure_configured()
        if error:
            return error

        if len(args) < 2 or not args[0] or not " ".join(args[1:]).strip():
            return "The syntax is !say to CONTACT MESSAGE"

        contact = args[0]
        message = " ".join(args[1:])
        contacts = self.get("contacts", {})
        if contact not in contacts:
            return f"Unknown contact: {contact}"

        number, _ = contacts[contact]
        from_contact = self.get_current_contact(mess)
        if from_contact not in contacts or not contacts[from_contact][1]:
            return f"No Twilio number configured for contact: {from_contact}"
        _, from_twilio = contacts[from_contact]

        twilio_response = VoiceResponse()
        twilio_response.say(message)
        self.next_action[contact] = (f"{contact} has picked up", twilio_response)
        base_url = self._base_url()
        self.client.calls.create(
            to=number,
            from_=from_twilio,
            url=f"{base_url}/next_action/{contact}/",
            status_callback=f"{base_url}/call_hangup/{contact}/",
            machine_detection="Enable",
        )

        return f"Valet: I am calling {contact} ({number})..."

    @webhook("/next_action/<string:contact>/", raw=True)
    def act_next_action(self, incoming_request, contact=None):
        params = parse_webhook_params(incoming_request)
        if params.get("CallStatus") == "completed":
            self._notify_room(f"Valet: {contact} hanged up")
            return twiml_response(VoiceResponse())
        self.log.debug("Next action for contact=%s", contact)
        if contact not in self.next_action:
            self.log.warning("No next action found for contact=%s", contact)
            return twiml_response(VoiceResponse())
        action_name, response = self.next_action[contact]
        self._notify_room(f"Valet: {action_name}...")
        return twiml_response(response)

    @webhook("/call_hangup/<string:contact>/", raw=True)
    def call_hangup(self, incoming_request, contact=None):
        self._notify_room(f"Valet: {contact}'s call has ended.")
        return "OK"

    @webhook("/incoming_call/", raw=True)
    def incoming_call(self, incoming_request):
        params = parse_webhook_params(incoming_request)
        called = params.get("Called")
        caller = params.get("Caller", "unknown")
        self.log.info("Incoming call to %s from %s", called, caller)
        twilio_response = VoiceResponse()
        for name, (real, twilio_number) in self.get("contacts", {}).items():
            if twilio_number and twilio_number == called:
                self._notify_room(
                    f"@{name} {caller} is calling you... what do you want to do ?\n\n"
                    "    !msg : answer it with a message\n"
                    "    !vm: redirect him to voicemail\n"
                    "    !fw NAME: redirect it to this other person"
                )
                twilio_response.say(f"Please wait a moment while we try to contact {name}")
                twilio_response.pause(length=10)
                twilio_response.dial(real)
                self.pending_calls[name] = params
                return twiml_response(twilio_response)
        return twiml_response(twilio_response)

    @webhook("/incoming_sms/", raw=True)
    def incoming_sms(self, incoming_request):
        params = parse_webhook_params(incoming_request)
        to_number = params.get("To")
        from_number = params.get("From", "unknown")
        body = params.get("Body", "")
        self.log.info("Incoming sms to %s from %s", to_number, from_number)
        for name, (_real, twilio_number) in self.get("contacts", {}).items():
            if twilio_number and twilio_number == to_number:
                self._notify_room(f'@{name} {from_number} is sending you an SMS :\n\n "{body}"')
        return twiml_response(MessagingResponse())

    @webhook("/incoming_vm/<string:contact>/", raw=True)
    def incoming_vm(self, incoming_request, contact=None):
        params = parse_webhook_params(incoming_request)
        from_number = params.get("From", "unknown")
        transcription = params.get("TranscriptionText", "")
        recording_url = params.get("RecordingUrl", "")
        self.log.info("Incoming vm to %s from %s", contact, from_number)
        self._notify_room(
            f"@{contact} {from_number} has left a message, here is what I understood from it :\n\n"
            f'    "{transcription}"\n\n'
            f"    Click here to listen to the audio message: {recording_url} "
        )
        return "OK"

    def set_next_action(self, contact: str, feedback: str, twilio_response: VoiceResponse) -> None:
        base_url = self._base_url()
        call = self.pending_calls[contact]
        call_sid = call.get("CallSid")
        if isinstance(call_sid, (list, tuple)):
            call_sid = call_sid[0] if call_sid else None
        self.next_action[contact] = (f"{contact}{feedback}", twilio_response)
        self.client.calls(call_sid).update(url=f"{base_url}/next_action/{contact}/")

    def answers_record_transcribe(
        self,
        contact: str,
        message: str = "Sorry. I am not available. Please leave a message.",
        feedback: str = " your caller is being asked to leave a message...",
    ) -> str:
        error = self._ensure_configured()
        if error:
            return error
        if contact not in self.pending_calls:
            return "No pending incoming call found."

        self.log.info("contact = %s", contact)
        twilio_response = VoiceResponse()
        twilio_response.say(message)
        twilio_response.record(
            transcribe=True,
            transcribe_callback=f"{self._base_url()}/incoming_vm/{contact}/",
        )
        self.set_next_action(contact, feedback, twilio_response)
        return "Valet: Notifying your caller."

    @botcmd
    def vm(self, mess, args):
        """Answer your incoming call with a standard voicemail message and record the caller.

        usage: !vm
        """
        return self.answers_record_transcribe(self.get_current_contact(mess))

    @botcmd
    def msg(self, mess, args):
        """Answer your incoming call with a custom message and record the response.

        usage: !msg I am busy at the office, please call back in one hour.
        """
        if not args or not args.strip():
            return "The syntax is !msg MESSAGE"
        return self.answers_record_transcribe(
            self.get_current_contact(mess),
            args.strip(),
            feedback=" your caller is listening to your message",
        )

    @botcmd
    def fw(self, mess, args):
        """Forward your incoming call to another registered contact.

        usage: !fw john
        """
        error = self._ensure_configured()
        if error:
            return error

        target = args.strip()
        if not target:
            return "The syntax is !fw NAME"

        contact = self.get_current_contact(mess)
        if contact not in self.pending_calls:
            return "No pending incoming call found."

        contacts = self.get("contacts", {})
        if target not in contacts:
            return f"Unknown contact: {target}"

        real, _twilio = contacts[target]
        twilio_response = VoiceResponse()
        twilio_response.dial(real)
        self.set_next_action(
            contact,
            f" your incoming call is forwarded to {target} ({real})",
            twilio_response,
        )
        return "Valet: trying to forward your call"

    @botcmd(split_args_with=" ")
    def sms_to(self, mess, args):
        """Send an SMS to the specified contact.

        usage: !sms to john Hey, how are you doing ?
        """
        error = self._ensure_configured()
        if error:
            return error

        if len(args) < 2 or not args[0] or not " ".join(args[1:]).strip():
            return "The syntax is !sms to CONTACT MESSAGE"

        contact = args[0]
        message = " ".join(args[1:])
        contacts = self.get("contacts", {})
        if contact not in contacts:
            return f"Unknown contact: {contact}"

        number, _ = contacts[contact]
        from_contact = self.get_current_contact(mess)
        if from_contact not in contacts or not contacts[from_contact][1]:
            return f"No Twilio number configured for contact: {from_contact}"
        _, from_twilio = contacts[from_contact]

        self.client.messages.create(to=number, from_=from_twilio, body=message)
        return f"Valet: I sent the message to {contact} ({number})..."

    @botcmd(split_args_with=" ")
    def add_contact(self, mess, args):
        """Add a contact to the contact list.

        !add contact NAME REAL_NUMBER [TWILIO_NUMBER]
        """
        cleaned = [arg for arg in args if arg]
        contacts = dict(self.get("contacts", {}))
        if len(cleaned) == 3:
            contacts[cleaned[0]] = (cleaned[1], cleaned[2])
        elif len(cleaned) == 2:
            contacts[cleaned[0]] = (cleaned[1], None)
        else:
            return "The syntax is !add contact NAME REAL_NUMBER [TWILIO_NUMBER]"
        self["contacts"] = contacts
        return f"Contact {cleaned[0]} added"

    @botcmd(split_args_with=" ")
    def del_contact(self, mess, args):
        """Remove a contact.

        ex : !del contact gbin
        """
        cleaned = [arg for arg in args if arg]
        if len(cleaned) != 1:
            return "The syntax is !del contact NAME"
        contacts = dict(self.get("contacts", {}))
        if cleaned[0] not in contacts:
            return f"Contact {cleaned[0]} not found"
        del contacts[cleaned[0]]
        self["contacts"] = contacts
        return f"Contact {cleaned[0]} deleted"

    @botcmd(split_args_with=" ")
    def contacts(self, mess, args):
        """List the currently registered contacts.

        ex : !contacts
        """
        contacts = self.get("contacts", {})
        if not contacts:
            return "No contacts registered."
        return "\n".join(f"{entry} -> re:{real} tw:{twilio}" for entry, (real, twilio) in contacts.items())

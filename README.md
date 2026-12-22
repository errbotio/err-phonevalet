err-phonevalet
==============

*This is a plugin for [errbot](https://errbot.io/)
to manage phone calls and SMS by chatting using [Twilio](https://www.twilio.com/).*


Installation
------------

### Using Errbot's `!repos install`

Execute `!repos install errbotio/err-phonevalet`.

Dependencies can be installed using `pip install -r requirements.txt` on the command line
or automatically by the bot by setting `AUTOINSTALL_DEPS = True` in your `config.py`.

### Using `pip` (entry point package)

```bash
pip install git+https://github.com/errbotio/err-phonevalet.git
```

Errbot will automatically discover the plugin via the `errbot.plugins` entry point.


Configuration
-------------

You need a [Twilio](https://www.twilio.com/) account and Errbot's built-in `Webserver` plugin
configured and reachable from Twilio.

Configure the plugin via chat:

```text
!plugin config PhoneValet {'ERR_SERVER_BASE_URL': 'https://server.domain.tld:3141', 'ACCOUNT_SID': 'AC...', 'AUTH_TOKEN': '...'}
```

Point your Twilio phone number webhooks to:

- Incoming voice calls: `<ERR_SERVER_BASE_URL>/incoming_call/`
- Incoming SMS messages: `<ERR_SERVER_BASE_URL>/incoming_sms/`


Usage
-----

Execute `!help PhoneValet` to get an overview of available commands.

### Examples

```text
!add contact alice +15550101 +15550199
!add contact bob +15550102
!contacts
!say to bob Don't forget the milk!
!sms to bob Hey, how are you doing?
!vm
!msg I am busy at the office, please call back in one hour.
!fw bob
!del contact bob
```


Testing & Development
---------------------

Requires Python 3.12 or newer.

1. Create a virtual environment and install the plugin with development dependencies:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install ".[dev]"
   ```

2. Run the test suite:

   ```bash
   pytest -v
   ```

3. Run linting, import sorting, and formatting checks (or install the git pre-commit hook):

   ```bash
   ruff check .
   ruff format --check .
   ```

   To run checks automatically before every commit:

   ```bash
   pre-commit install
   pre-commit run --all-files
   ```

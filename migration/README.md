# Migration

Bring agents you already have into The Matrix, and copy wallet and on-chain
data from other platforms into local JSON files. There are ten importers in
two groups. They run from the command line; no agent or gateway
route calls them.

## Wallet and on-chain data

Each of these is its own command. It reads an export file or a public API
for one address and writes what it found as JSON under `imported/<platform>/`
(`--output` changes the directory; `imported/` is git-ignored). Nothing is
written into the gateway's database, and no private key is read.

| Platform | Importer | Reads | Writes |
|----------|----------|-------|--------|
| MetaMask | `metamask_importer.py` | a MetaMask JSON export (`--input`) | one file per wallet address |
| Coinbase | `coinbase_importer.py` | a Coinbase CSV export (`--input`) | `transactions.json` |
| OpenSea | `opensea_importer.py` | the OpenSea v2 API for `--address` (`--api-key` optional) | the address's NFTs |
| ENS | `ens_importer.py` | The Graph's ENS subgraph for `--address` | the address's ENS names |
| Snapshot | `snapshot_importer.py` | the Snapshot GraphQL API for `--address` | the address's votes |

```bash
python3 -m migration.metamask_importer --input export.json
python3 -m migration.coinbase_importer --input transactions.csv
python3 -m migration.opensea_importer --address 0x...
python3 -m migration.ens_importer --address 0x...
python3 -m migration.snapshot_importer --address 0x...
```

An address must be `0x` and 40 hex digits; each file is named after the
whole address, lowercased (`<address>_nfts.json`, `<address>.json` for
MetaMask). When an API refuses or cannot be reached the command says so,
writes nothing and exits with status 1; "none found" (status 0) means the
API answered with none.

## Agents from other frameworks

One command, `migrate.py`, converts agent definitions from another framework
into The Matrix's agent format. It detects the framework, or you name it.

| Framework | Importer | `--framework` |
|-----------|----------|---------------|
| LangChain | `langchain_importer.py` | `langchain` |
| AutoGPT | `autogpt_importer.py` | `autogpt` |
| OpenAI Assistants | `openai_assistants_importer.py` | `openai` |
| CrewAI | `crewai_importer.py` | `crewai` |
| Any framework, from a plain JSON or YAML definition | `generic_importer.py` | `generic` |

```bash
python3 -m migration.migrate --source /path/to/project --detect
python3 -m migration.migrate --source /path/to/project [--framework auto] [--workspace .]
```

Detection tries AutoGPT (`ai_settings.yaml`), then OpenAI (a JSON assistant
object, a list of them, or the saved `GET /v1/assistants` list response),
then CrewAI (its `config/agents.yaml`, or Python importing `crewai`), then
LangChain, and falls back to a generic JSON or YAML definition. Python
source is parsed, never run. A source that is not a directory, or in which
no agent definition was found, is an error and nothing is written.

Each imported agent is written to `<workspace>/agents/<name>/` as
`identity.md` and `import_meta.json`, plus `tools.json` when it had tools.
Skills that come with it are written to `<workspace>/skills/<skill>.yaml`,
and the gateway loads every YAML file in `skills/` as a tool the agents can
call, so read those before you start the gateway. The gateway reads
`agents/<name>/identity.md` as that agent's prompt, so an import never
writes over Trinity, Neo or Morpheus, a packaged skill, or an agent or skill
file it did not write: it uses `<name>_imported` (or `<name>_2` for a second
agent of one name) and says so in the warnings. Names are reduced to
lowercase letters, digits, `_` and `-`. `base.py` holds what the five share.

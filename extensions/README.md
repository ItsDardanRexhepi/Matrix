# The Matrix Component Registry

The component registry is the machine-readable manifest of the blockchain
services the Matrix platform offers, one component per category of the
capability catalog (`runtime/capabilities/catalog.py`). It is read by:

1. **MTRX iOS app** — fetches the registry on launch to discover available
   components and their tier requirements
2. **Web interface** — renders the component grid with real-time availability

The gateway only serves the file; it does not read the tiers in it, and
nothing on the backend gates an action by tier (see the note below).

## Registry Endpoint

```
GET /extensions/registry
```

Returns the full `registry.json` as JSON. No authentication required.

```
GET /extensions/registry/{component_id}
```

Returns a single component entry by ID, or `404` when no component has that
ID. Unlike the full registry this route is not public: it takes the operator
key (`Authorization: Bearer <key>`), and an anonymous caller is answered
`401` (gateway/server.py `_public_paths` lists only `/extensions/registry`).

## Adding a New Component

1. Add the service implementation under `runtime/blockchain/services/{service_name}/`
2. Add action entries to `ACTION_MAP` in `runtime/blockchain/services/service_dispatcher.py`
3. Add each action to the capability catalog, `runtime/capabilities/catalog.py`,
   under one of its `CATEGORIES`
4. Add the actions to that category's component in `extensions/registry.json`
   (its `id` and `category` are the catalog category's id), or a component
   for a category the registry does not list yet:

```json
{
  "id": "storage",
  "name": "Storage",
  "description": "2 capabilities in the Storage category",
  "category": "storage",
  "min_tier": "free",
  "limits": {
    "free": {},
    "pro": {},
    "enterprise": {"unlimited": true}
  },
  "gateway_actions": ["your_action_1", "your_action_2"],
  "icon": "externaldrive",
  "available": true,
  "capability_count": 2
}
```

   `capability_count` is the number of `gateway_actions`, and the file's
   `total_capabilities` and `total_categories` are the sums over its
   components. Set `available` to `true` only when at least one of the
   component's actions is available in the catalog.
5. Validate against `schema.json`. `tests/test_the_registry_is_what_its_schema_and_catalog_say.py`
   does that, and checks the counts and `available` against the catalog;
   `tests/test_registry_advertises_only_real_actions.py` fails on an action
   `ACTION_MAP` does not have.
6. Add intent mappings to `runtime/chat/intent_actions.py`

Note: Feature gating (free/pro/enterprise tiers) is enforced client-side
in the MTRX iOS app via StoreKit and Apple IAP. The backend exposes all
extensions uniformly; the app decides which are available per tier.

## Tier Requirements

| Tier | Description |
|------|-------------|
| `free` | Generous limits for personal use |
| `pro` | Higher limits, priority responses, early access |
| `enterprise` | Unlimited usage, team accounts, API access |

Subscription pricing is defined in the MTRX iOS app.

Each component's `limits` maps a tier to that tier's limit object. In the
shipped registry the `free` and `pro` objects are empty and `enterprise` is
`{"unlimited": true}`. A limit of `-1` means unlimited. Boolean limits
(`true`/`false`) indicate feature availability rather than count-based limits.

## How the MTRX App Uses It

The iOS `ComponentRegistry` class fetches this endpoint on launch:

```swift
func load() async {
    let url = URL(string: "\(gatewayURL)/extensions/registry")!
    let (data, _) = try await URLSession.shared.data(from: url)
    let manifest = try JSONDecoder().decode(ComponentManifest.self, from: data)
    self.components = manifest.components
}
```

Components are filtered by the user's current tier before display.

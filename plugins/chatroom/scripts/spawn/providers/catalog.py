# Adattato da free-claude-code (Alishahryar1), AGPL-3.0-only, commit 707b6dd: src/free_claude_code/config/provider_catalog.py
# e src/free_claude_code/providers/credential_validation.py (le sonde di verifica delle chiavi)
"""The providers of the spawn mode: the ones with free models, in the order the "Prepara spawn" card lists them.

Each entry: name, base URL (OpenAI-compatible Chat Completions), where to sign up and create the key, the environment
variable that may hold a key, how the key travels (auth), extra fields the provider needs (Cloudflare: the account ID),
and the probe that checks a key without generating anything (verify: path or absolute URL, the field a good answer has,
the statuses that mean "rejected"); all_free: the free tier covers every model of the provider (its model list has
no prices), else a model is free when its own entry says so. A provider without a probe can only be "unverified": a public model list cannot tell
a good key from a bad one. Subscription providers (ChatGPT, Copilot, Kimi Code, coding plans) are left out on purpose.

Fields added in 1.3.7: not_free = the reason a host is not counted as free any more (a payment method is needed, the free
models need another tool): its keys stay in the setup card with the reason, but keys.load() gives nothing for it, so no
free route uses it; nokey = the host answers without any key (keys.load() gives an empty key; unlike 'anon', a key that is optional and dropped when the host refuses it); limits = (requests a
minute, in flight, 'key' or 'model') for the limiter, daily / monthly / tpd = the published caps (requests, tokens);
free_ids = a regex of the model ids that are free (also where the list has prices), free_max_out = free up to this price
per 1M output tokens; privacy = what the host does with the prompts ('trains', 'logs', 'staff' or 'none'; '' = its pages do
not say), shown in the setup card; privacy_note = the same in the host's own terms, when the four words are too short; terms =
the page that says it; unconfirmed = what its pages do not say (shown in the setup card). A new host also needs its line in
openai_compat.PROFILES (a test checks it)."""

FREE = {
    'open_router': {'name': 'OpenRouter', 'base': 'https://openrouter.ai/api/v1', 'signup': 'https://openrouter.ai/keys',
                    'env': 'OPENROUTER_API_KEY', 'pkce': True, 'offer': '20 :free models',
                    'verify': ('/key', 'data', (401,))},
    'nvidia_nim': {'all_free': True, 'name': 'NVIDIA NIM', 'base': 'https://integrate.api.nvidia.com/v1', 'signup': 'https://build.nvidia.com/settings/api-keys',
                   'env': 'NVIDIA_NIM_API_KEY', 'offer': 'whole catalog, rate limited'},
    'groq': {'all_free': True, 'name': 'Groq', 'base': 'https://api.groq.com/openai/v1', 'signup': 'https://console.groq.com/keys',
             'env': 'GROQ_API_KEY', 'offer': 'free tier', 'verify': ('/models', 'data', (401,))},
    'gemini': {'all_free': True, 'name': 'Google AI Studio', 'base': 'https://generativelanguage.googleapis.com/v1beta/openai', 'signup': 'https://aistudio.google.com/apikey',
               'env': 'GEMINI_API_KEY', 'offer': 'free tier', 'verify_auth': 'x-goog-api-key',
               'verify': ('https://generativelanguage.googleapis.com/v1beta/models?pageSize=1', 'models', ()),
               # the OpenAI-compatible layer answers 404 to its own model list: the native one, with Google's own header
               'models': ('https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000', 'gemini')},
    'mistral': {'all_free': True, 'name': 'Mistral La Plateforme', 'base': 'https://api.mistral.ai/v1', 'signup': 'https://console.mistral.ai/',
                'env': 'MISTRAL_API_KEY', 'offer': 'Experiment plan', 'verify': ('/models', 'data', ())},
    'mistral_codestral': {'all_free': True, 'name': 'Mistral Codestral', 'base': 'https://codestral.mistral.ai/v1', 'signup': 'https://console.mistral.ai/',
                          'env': 'CODESTRAL_API_KEY', 'offer': 'codestral, devstral'},
    # 29/11/2026, inference-docs.cerebras.ai/support/rate-limits: a $5 credit trial of 30 days, and it needs a verified payment method
    'cerebras': {'name': 'Cerebras', 'base': 'https://api.cerebras.ai/v1', 'signup': 'https://cloud.cerebras.ai',
                 'env': 'CEREBRAS_API_KEY', 'offer': 'credit trial', 'verify': ('/models', 'data', ()),
                 'not_free': 'a $5 credit trial of 30 days that needs a verified payment method'},
    # 29/11/2026, docs.sambanova.ai/docs/en/models/rate-limits: "Free Tier: applied when there is no payment method linked", two models
    'sambanova': {'name': 'SambaNova', 'base': 'https://api.sambanova.ai/v1', 'signup': 'https://cloud.sambanova.ai/apis',
                  'env': 'SAMBANOVA_API_KEY', 'offer': '2 models, 20 requests a day', 'verify': ('/models', 'data', ()),
                  'free_ids': r'^(gpt-oss-120b|gemma-4-31b-it)$', 'limits': (20, 1, 'model'), 'daily': 20, 'tpd': 200000},
    'cohere': {'all_free': True, 'name': 'Cohere', 'base': 'https://api.cohere.ai/compatibility/v1', 'signup': 'https://dashboard.cohere.com/api-keys',
               'env': 'COHERE_API_KEY', 'offer': 'trial key', 'verify': ('https://api.cohere.com/v1/models?page_size=1', 'models', (401, 498))},
    'cloudflare': {'all_free': True, 'name': 'Cloudflare Workers AI', 'base': 'https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1',
                   'signup': 'https://dash.cloudflare.com/profile/api-tokens', 'env': 'CLOUDFLARE_API_TOKEN', 'offer': 'daily free neurons',
                   'extra': ('account_id',), 'verify': ('https://api.cloudflare.com/client/v4/accounts/{account_id}/tokens/verify', 'result', (401,)),
                   # an account token (the dashboard's default) is only known to its account's endpoint; a user token to /user
                   'verify_fallback': ('https://api.cloudflare.com/client/v4/user/tokens/verify', 'result', (401,)),
                   # /ai/v1/models answers 405: the account's model search, in OpenRouter's format (as free-claude-code asks it)
                   'models': ('https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/models/search?format=openrouter', 'openai')},
    # 29/11/2026, huggingface.co/docs/inference-providers/pricing: free users have no monthly credits, credits are bought
    'huggingface': {'name': 'Hugging Face', 'base': 'https://router.huggingface.co/v1', 'signup': 'https://huggingface.co/settings/tokens',
                    'env': 'HUGGINGFACE_API_KEY', 'offer': 'credits to buy', 'verify': ('https://huggingface.co/api/whoami-v2', 'name', (401,)),
                    'not_free': 'free accounts have no included credits: using it means buying credits'},
    'siliconflow': {'name': 'SiliconFlow', 'base': 'https://api.siliconflow.com/v1', 'signup': 'https://cloud.siliconflow.com/account/ak',
                    'env': 'SILICONFLOW_API_KEY', 'offer': 'small models free', 'verify': ('/user/info', 'data', (401,))},
    'ollama_cloud': {'all_free': True, 'name': 'Ollama Cloud', 'base': 'https://ollama.com/v1', 'signup': 'https://ollama.com/settings/keys',
                     'env': 'OLLAMA_API_KEY', 'offer': 'free quota'},
    'kilo': {'name': 'Kilo', 'base': 'https://api.kilo.ai/api/gateway', 'signup': 'https://app.kilo.ai', 'env': 'KILO_API_KEY', 'offer': 'free models',
             'anon': True},                         # free models answer without a key too (200 requests an hour per IP, Kilo's docs)
    # 29/11/2026, opencode.ai/docs/zen: "Free-tier chat models require OpenCode"; other clients use the paid models (the CLI arm runs `opencode run`)
    'opencode_zen': {'name': 'OpenCode Zen', 'base': 'https://opencode.ai/zen/v1', 'signup': 'https://opencode.ai/auth',
                     'env': 'OPENCODE_API_KEY', 'offer': 'free models inside OpenCode only',
                     'not_free': 'the free models work only inside OpenCode; its API is paid (use the OpenCode CLI arm instead)'},
    'vercel': {'name': 'Vercel AI Gateway', 'base': 'https://ai-gateway.vercel.sh/v1', 'signup': 'https://vercel.com/docs/ai-gateway',
               'env': 'AI_GATEWAY_API_KEY', 'offer': 'credits and free models', 'verify': ('/credits', 'balance', (401,))},
    'zenmux': {'name': 'ZenMux', 'base': 'https://zenmux.ai/api/v1', 'signup': 'https://zenmux.ai/platform/pay-as-you-go',
               'env': 'ZENMUX_API_KEY', 'offer': '2 free models'},
    'orcarouter': {'name': 'OrcaRouter', 'base': 'https://api.orcarouter.ai/v1', 'signup': 'https://www.orcarouter.ai/console',
                   'env': 'ORCAROUTER_API_KEY', 'offer': '5 free models', 'verify': ('/models', 'data', (401,))},
    'tokenrouter': {'name': 'TokenRouter', 'base': 'https://api.tokenrouter.com/v1', 'signup': 'https://www.tokenrouter.com/',
                    'env': 'TOKENROUTER_API_KEY', 'offer': 'glm-5.3 free'},
    'nararoute': {'name': 'NaraRoute', 'base': 'https://router.bynara.id/v1', 'signup': 'https://router.bynara.id/keys',
                  'env': 'NARAROUTE_API_KEY', 'offer': 'free models', 'verify': ('/models', 'data', (401,))},
    'xkiro': {'name': 'xKiro', 'base': 'https://api.xkiro.com/v1', 'signup': 'https://xkiro.com/dashboard/api/keys',
              'env': 'XKIRO_API_KEY', 'offer': ':free models', 'verify': ('/usage', 'windows', (401,)),
              'quota_usage': '/usage'},              # its free tier is a daily token quota: every listed model is free while /usage shows one open
    # 9/12/2026, api.llm7.io/v1/models: every model on the pro or turbo tier, with a price per token and usage_based_only
    'llm7': {'name': 'LLM7', 'base': 'https://api.llm7.io/v1', 'signup': 'https://dash.llm7.io/', 'env': 'LLM7_API_KEY', 'offer': 'paid per token',
             'not_free': 'its model list prices every model per token (pro and turbo tiers): no free tier left'},
    'zai_api': {'name': 'Z.ai API', 'base': 'https://api.z.ai/api/paas/v4', 'signup': 'https://z.ai/manage-apikey/apikey-list',
                'env': 'ZAI_API_KEY', 'offer': 'glm flash free', 'free_ids': 'flash'},   # no prices in its list: the flash models are the free ones
    'agnes': {'name': 'Agnes AI', 'base': 'https://apihub.agnes-ai.com/v1', 'signup': 'https://agnes-ai.com/', 'env': 'AGNES_API_KEY',
              'offer': '3 flash models free'},
    # 29/11/2026: neither platform.poolside.ai nor docs.poolside.ai says anything about a free tier or a free period; the
    # free Laguna models stay reachable through OpenRouter and the other gateways that list them at price 0
    'poolside': {'name': 'Poolside', 'base': 'https://inference.poolside.ai/v1', 'signup': 'https://platform.poolside.ai/',
                 'env': 'POOLSIDE_API_KEY', 'offer': 'free offer not confirmed',
                 'not_free': 'its official pages do not say it is free (the Laguna models are free through OpenRouter)'},
    # ---- 1.3.7: hosts read on their official pages on 29/11/2026. No page says a card, a payment, a phone or a document is needed
    # at sign-up; what a page does NOT say is written in 'unconfirmed' (shown in the setup card). limits = what the pages publish.
    # OVHcloud: one model list and one chat ("Reply with OK", gpt-oss-120b, answered "OK") were sent with no key on 29/11/2026;
    # the others have no key saved here, so nothing was sent: the key is made by the user and the card says what is unconfirmed.
    'ovhcloud': {'all_free': True, 'name': 'OVHcloud AI Endpoints', 'base': 'https://oai.endpoints.kepler.ai.cloud.ovh.net/v1',
                 'signup': 'https://www.ovhcloud.com/en/public-cloud/ai-endpoints/', 'env': 'OVH_AI_ENDPOINTS_ACCESS_TOKEN',
                 'offer': 'no key: 2 requests a minute per IP and model', 'nokey': True, 'limits': (2, 1, 'model'),
                 'privacy': 'none', 'terms': 'https://docs.ovhcloud.com/en/guides/public-cloud/ai-machine-learning/ai-endpoints-capabilities'},
    'requesty': {'name': 'Requesty', 'base': 'https://router.requesty.ai/v1', 'signup': 'https://app.requesty.ai/sign-up',
                 'env': 'REQUESTY_API_KEY', 'offer': '13 free models, 200 requests a day',
                 'free_ids': r'^(nvidia/nemotron-3-ultra-550b-a55b|nvidia/nemotron-3-super-120b-a12b|nvidia/nemotron-3-nano-30b-a3b|'
                             r'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning|nvidia/nemotron-3\.5-lightning-30b-a3b|nvidia/muse-glimmer-30b|'
                             r'poolside/laguna-xs\.2|poolside/laguna-m\.1|google/gemma-4-31b-it|mistral/leanstral-1-5|novita/ling-3\.1-flash|'
                             r'novita/inclusionai/ling-3\.0-tiny)$',
                 'limits': (20, 1, 'key'), 'daily': 200, 'privacy': 'logs', 'terms': 'https://docs.requesty.ai/features/free-models',
                 'unconfirmed': 'its pages say free models need no card, but not whether the sign-up does; no policy for the free models'},
    'inferbase': {'name': 'Inferbase', 'base': 'https://api.inferbase.ai/v1', 'signup': 'https://inferbase.ai/',
                  'env': 'INFERBASE_API_KEY', 'offer': 'managed models up to $2 per 1M output, 100 a day',
                  'free_max_out': 2.0, 'limits': (10, 1, 'key'), 'daily': 100, 'monthly': 5000, 'privacy': 'logs',
                  'terms': 'https://inferbase.ai/terms',
                  'unconfirmed': 'its pages give only the host api.inferbase.ai: the /v1 path is a guess; the free models are not listed '
                                 '(read as: managed models up to $2 per 1M output tokens)'},
    'routeway': {'name': 'Routeway', 'base': 'https://api.routeway.ai/v1', 'signup': 'https://routeway.ai/',
                 'env': 'ROUTEWAY_API_KEY', 'offer': ':free models, 20 requests a minute, 200 a day',
                 'limits': (20, 1, 'key'), 'daily': 200, 'privacy': '', 'terms': 'https://docs.routeway.ai/getting-started/faq',
                 'unconfirmed': 'its pages do not say whether the free plan needs a card, nor what it does with the prompts'},   # :free on the id = the provider's flag
    'tokenharbor': {'name': 'Token Harbor', 'base': 'https://tokenharbor.ai/v1', 'signup': 'https://tokenharbor.ai/',
                    'env': 'TOKENHARBOR_API_KEY', 'offer': 'DeepSeek V4.1 Flash and MiMo V2.6 Flash, enabled in the dashboard',
                    'free_ids': r'(deepseek-v4\.1-flash|mimo-v2\.6-flash)', 'limits': (60, 2, 'key'), 'privacy': 'staff',
                    'terms': 'https://tokenharbor.ai/pricing',
                    'unconfirmed': 'the size of the free allowance is not published; its pages say nothing on a phone or document at sign-up'},
    'opentyphoon': {'name': 'OpenTyphoon', 'base': 'https://api.opentyphoon.ai/v1', 'signup': 'https://playground.opentyphoon.ai/api-key',
                    'env': 'TYPHOON_API_KEY', 'offer': 'free key, 200 requests a minute', 'free_ids': r'^typhoon-v2',
                    'limits': (200, 2, 'key'), 'privacy': '', 'terms': 'https://docs.opentyphoon.ai/en/',
                    'unconfirmed': 'its pages say nothing on data, terms or what the sign-up asks'},
    'cheapllm': {'name': 'cheapllm.shop', 'base': 'https://cheapllm.shop/v1', 'signup': 'https://cheapllm.shop/',
                 'env': 'CHEAPLLM_API_KEY', 'offer': 'deepseek-v4.1-flash, one request at a time', 'all_free': True,
                 'limits': (30, 1, 'key'), 'privacy': 'none', 'terms': 'https://cheapllm.shop/terms',     # free requests: your own use, no proxy, no shared keys
                 'unconfirmed': 'the address is read from its /v1/chat/completions line; it is a beta with one model'},
    'freeinference': {'name': 'FreeInference (Harvard)', 'base': 'https://freeinference.org/v1', 'signup': 'https://freeinference.org/',
                      'env': 'FREEINFERENCE_API_KEY', 'offer': 'quota not published, email only', 'all_free': True,
                      'limits': (20, 1, 'key'), 'privacy': 'trains', 'privacy_note': 'logs every prompt and may publish them, anonymized', 'terms': 'https://freeinference.org/terms',   # logs every prompt, may publish them anonymized
                      'unconfirmed': 'the quota is not published ("without guarantee")'},
    'novita': {'name': 'Novita', 'base': 'https://api.novita.ai/openai/v1', 'signup': 'https://novita.ai/settings/key-management',
               'env': 'NOVITA_API_KEY', 'offer': '1 free model',
               'verify': ('https://api.novita.ai/openapi/v1/billing/balance/detail', 'availableBalance', ())},
}

# not a model provider: the benchmark data of the catalog (decision D2: free key, 100 requests a day), asked for in the
# same first setup. Its probe spends one of the 100 requests.
ARTIFICIAL_ANALYSIS = {'name': 'Artificial Analysis', 'base': 'https://artificialanalysis.ai/api/v2', 'signup': 'https://artificialanalysis.ai/',
                       'env': 'ARTIFICIAL_ANALYSIS_API_KEY', 'offer': 'benchmarks, 100 requests a day', 'auth': 'x-api-key',
                       'verify': ('/data/llms/models', 'data', (401, 403))}

# What the older hosts' own pages say about the prompts (29/11/2026, read on the page unless the note says otherwise); the
# hosts not listed here are not checked yet, and the setup card says in one line that free hosts often keep what you send.
PRIVACY = {
    'gemini': {'privacy': 'staff', 'terms': 'https://aistudio.google.com/docs/terms',
               'privacy_note': 'unpaid quota: Google improves its products with your prompts and people may read them (not in the EEA, UK or Switzerland, where the paid terms apply)'},
    'groq': {'privacy': 'logs', 'terms': 'https://console.groq.com/docs/your-data',
             'privacy_note': 'keeps nothing by default, but may log requests up to 30 days for errors or abuse; training on them is not stated',
             'unconfirmed': 'its page does not say whether it trains on prompts'},
    'cloudflare': {'privacy': 'none', 'terms': 'https://developers.cloudflare.com/workers-ai/platform/data-usage/',
                   'privacy_note': 'says it does not train on your content and keeps nothing of a plain request'},
    'ollama_cloud': {'privacy': 'none', 'terms': 'https://ollama.com/privacy',
                     'privacy_note': 'says it does not train on your prompts and keeps them only for the request'},
    'nvidia_nim': {'privacy': 'trains', 'terms': 'https://build.nvidia.com/',
                   'privacy_note': 'the trial terms let NVIDIA use your content to improve its products, models included',
                   'unconfirmed': 'read from third parties quoting section 3.3 of the trial terms, not from the terms page'},
    'mistral': {'terms': 'https://help.mistral.ai/en/articles/455207-can-i-opt-out-of-my-input-or-output-data-being-used-for-training',
                'unconfirmed': 'its pages disagree on whether the free plan trains on prompts; the opt-out is in the Admin Console'},
    'cohere': {'terms': 'https://cohere.com/data-usage-policy',
               'unconfirmed': 'trial keys fall under its general terms and the training default is not stated'},
    'open_router': {'terms': 'https://openrouter.ai/docs/guides/privacy/logging',
                    'unconfirmed': "each free model's provider has its own policy; an account setting decides whether providers that train are used"},
}
for _p, _v in PRIVACY.items():
    FREE[_p].update(_v)

ALL = {**FREE, 'artificial_analysis': ARTIFICIAL_ANALYSIS}


class UnknownProvider(ValueError, KeyError):
    """a ValueError for the viewer and the cards (they answer 400 with it), a KeyError for older callers"""

    def __str__(self):
        return str(self.args[0])


def get(provider):
    """the entry of one provider, or UnknownProvider naming the known ones"""
    try:
        return ALL[provider]
    except KeyError:
        raise UnknownProvider(f'unknown provider {str(provider)[:40]!r}; known: {", ".join(ALL)}') from None


def not_free(provider):
    """why a host is not counted as free any more (its entry's 'not_free'), or '' for a host that is; unknown host: ''"""
    return str(ALL.get(provider, {}).get('not_free') or '')


def free_hosts():
    """the hosts a free route may use: FREE without the ones that are not free any more"""
    return [p for p in FREE if not not_free(p)]


def base_url(provider, extra=None):
    """the provider's base URL with its extra fields filled (Cloudflare's account ID)"""
    return get(provider)['base'].format(**(extra or {}))


def auth_headers(provider, key, verify=False):
    """how the key travels: a bearer token, or the provider's own header (verify: the one its key probe needs)"""
    p = get(provider)
    how = (p.get('verify_auth') if verify else None) or p.get('auth', 'bearer')
    if not key:
        return {}                                    # anonymous: only a provider marked 'anon'
    return {'Authorization': f'Bearer {key}'} if how == 'bearer' else {how: key}

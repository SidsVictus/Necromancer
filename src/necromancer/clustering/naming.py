"""Name domains from their members' words, with no LLM.

Class-based TF-IDF: each cluster is treated as one big document made of its
members' topics, descriptions, summaries and opening README prose. A word
scores high when many members use it and the rest of the corpus does not.
Counts are per repo (a word counts once per repo), so one README that
repeats a word fifty times cannot name a cluster.

An LLM or a person can rename a domain later: set ``name_source`` to 'llm'
or 'manual' and the rebuild keeps the name while the cluster survives.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

#: Words that say nothing about what a project is for.
GENERIC_WORDS = frozenset("""
github gitlab repo repos repository repositories project projects library libraries lib libs package packages
module modules tool tools toolkit toolset utility utilities util utils framework frameworks sdk
simple simplest easy easily fast faster fastest lightweight powerful modern minimal minimalist tiny small
open source opensource free based using use used uses usage user users written write writing implementation
implementations implemented implement support supports supported supporting provide provides provided
providing allow allows allowing enable enables feature features including include includes included built build
builds building make makes making way ways new just like work works working code codes coding app apps
application applications software official version versions etc also set help helps helping want need needs
one two three high performance better best quick quickly https http www com org io md license licensed
mit apache gpl readme docs doc documentation example examples demo demos sample samples get getting got
run running runs start started thing things lot lots good great really even much many every various different
own within without across around via per now currently still already always available able
python python3 rust rustlang go golang javascript js typescript ts node nodejs npm pip pypi cargo crate crates
rs py java kotlin swift ruby php csharp cpp lang language languages
core main basic complete extensible flexible robust reliable secure safe efficient scalable production ready
wrapper wrappers contains contain containing information major author authors default type types updated
update updates daily create creates created creating plain share shared manage managing self key keys
developer developers development dev devs community team welcome contributions contributing issue issues
pull request requests release releases stable latest beta alpha experimental status note notes please
want wanted feel today day days year years time times officially external level change changes access
service services term long short top bottom left right inside outside instead
install installs installation installing installed dependencies dependency following follow folder folders
commit commits compiled compile compiles try tries read reads method methods structure fully line lines
starts aims emits additional wish init mailing groups profile look looks ultimate swap typed calls count
counts fetches raw filter merged merge maintainer maintainers continuous upstream fork forked original
copy paste click button screen open opens step steps guide tutorial setup quick done ready stuff
follows breaking check checks learn learning primarily public people implements option options shows ms
return returns error errors v1 v2 v3 endpoints endpoint responses numbers specification definition
directory environment environments multiple tag tags drag star stars history cron track sync bundle submit
hacktoberfest website presets zero ia par aims along various similar specific specifically entire allows
lets let things anything everything everyone whatever whenever wherever single multi real world
contributors contributor report reports flag flags doing changed directly automatically automatic cases formats
rich throughput interaction possible env resilient efficient lean smart native fully custom customizable
""".split())

#: Function words of other Latin-script languages. Without them, a cluster
#: held together only by being written in Spanish or French has no name and
#: is dissolved rather than shown as a topic.
FOREIGN_STOPWORDS = frozenset("""
de del la las el los en un una unos unas por para con sin que es son su sus como mas pero al lo se le les des
du et est une sur pas dans pour qui ou avec ce cette sont il elle nous vous ils au aux da do dos das em um uma
os ao na nas no nos não der die das und ist mit von zu ein eine nicht den dem auf für sich auch als wie oder
il di che per non della dei delle gli si
""".split())

#: Broad words that never name a domain on their own or as one half of a
#: pair ("Runtime and API"). They are fine inside a phrase that has a real
#: subject word ("File Manager", "API Gateway").
FILLER = frozenset("""
api apis data file files client clients server servers model models engine engines platform platforms system
systems manager managers string strings rules rule analysis configuration config resources resource generation
progressive dimensions dimension management content information web online tool tools level binary chain list
lists mode modes runtime runtimes app apps project projects interface interfaces integration integrations
protocol protocols query queries window windows frame frames layout layouts account accounts workspace
workspaces format formats script scripts process processing pipeline pipelines component components module
handler handlers request requests response control controls task tasks job jobs function functions object
objects value values event events local remote native cross device devices software stack service
user users build test tests deploy automated backend frontend fullstack wrapper sdk sdks cli command commands
collection collections source sources open free fast best simple framework frameworks library libraries
support based kit hub center studio core lab labs suite ai cloud site sites output outputs document documents
plugin plugins extension extensions desktop mobile research session sessions memory implementation
network networks html finance image images
""".split())

#: The emptiest filler: a phrase made only of these says nothing ("API Client"),
#: while "File Manager" or "Window Manager" is a real kind of project.
EMPTY = frozenset("""
api apis data app apps project projects system systems tool tools list lists mode modes runtime runtimes
client clients server servers platform platforms framework frameworks library libraries sdk sdks based
support kit hub core service services interface interfaces stack module integration integrations
""".split())

#: Kept for callers that used the old name.
WEAK_ALONE = FILLER

#: Things people browse by kind: a name ending in one reads better plural
#: ("Terraform Providers", "Discord Bots").
KIND_NOUNS = frozenset("""
provider bot agent plugin extension operator theme game emulator skill template parser driver integration
dashboard font icon widget component hook action workflow dataset feed controller scraper crawler compiler
interpreter launcher binding gateway proxy database queue notebook browser shell addon mod wallpaper container
library framework editor client server app tool sdk cli api model engine manager generator converter viewer
player bridge exporter importer adapter connector sensor camera keyboard router firewall scanner linter
formatter benchmark tracker bundler runner wiki blog portfolio dotfile config script service
""".split())

#: How words should look in a title. Anything not here gets ordinary title case.
DISPLAY = {
    "ai": "AI", "llm": "LLM", "llms": "LLMs", "api": "API", "apis": "APIs", "cli": "CLI", "ui": "UI", "ux": "UX",
    "gpu": "GPU", "cpu": "CPU", "sql": "SQL", "nosql": "NoSQL", "orm": "ORM", "http": "HTTP", "mcp": "MCP",
    "json": "JSON", "yaml": "YAML", "toml": "TOML", "css": "CSS", "html": "HTML", "ide": "IDE", "sdk": "SDK",
    "jwt": "JWT", "oauth": "OAuth", "aws": "AWS", "gcp": "GCP", "k8s": "K8s", "iot": "IoT", "rss": "RSS",
    "pdf": "PDF", "ocr": "OCR", "nlp": "NLP", "rag": "RAG", "cms": "CMS", "crm": "CRM", "erp": "ERP", "dns": "DNS",
    "vpn": "VPN", "ssh": "SSH", "tcp": "TCP", "udp": "UDP", "rpc": "RPC", "grpc": "gRPC", "wasm": "Wasm",
    "gui": "GUI", "tui": "TUI", "vr": "VR", "ar": "AR", "3d": "3D", "2d": "2D", "os": "OS", "db": "DB",
    "etl": "ETL", "ci": "CI", "cd": "CD", "devops": "DevOps", "graphql": "GraphQL", "github": "GitHub",
    "macos": "macOS", "ios": "iOS", "webassembly": "WebAssembly", "postgresql": "PostgreSQL", "postgres": "Postgres",
    "mongodb": "MongoDB", "mysql": "MySQL", "sqlite": "SQLite", "vscode": "VS Code",
    "webgl": "WebGL", "webgpu": "WebGPU", "websocket": "WebSocket", "websockets": "WebSockets", "openai": "OpenAI",
    "chatgpt": "ChatGPT", "pytorch": "PyTorch", "tensorflow": "TensorFlow", "fastapi": "FastAPI",
    "nextjs": "Next.js", "nestjs": "NestJS", "vuejs": "Vue.js", "reactjs": "React", "jsx": "JSX", "svg": "SVG",
    "url": "URL", "urls": "URLs", "id": "ID", "ids": "IDs", "csv": "CSV", "xml": "XML", "p2p": "P2P",
    "ollama": "Ollama", "esp32": "ESP32", "ebpf": "eBPF", "neovim": "Neovim", "nvim": "Neovim",
    "eslint": "ESLint", "oidc": "OIDC", "saml": "SAML", "sso": "SSO", "smtp": "SMTP", "imap": "IMAP", "s3": "S3",
    "kv": "KV", "ml": "ML", "cuda": "CUDA", "onnx": "ONNX", "mqtt": "MQTT", "ble": "BLE", "usb": "USB",
    "tls": "TLS", "ssl": "SSL", "pki": "PKI", "gis": "GIS", "gpt": "GPT", "ipfs": "IPFS", "evm": "EVM",
    "nft": "NFT", "defi": "DeFi", "k3s": "K3s", "wsl": "WSL", "qr": "QR", "tailwindcss": "Tailwind CSS",
    "latex": "LaTeX", "openapi": "OpenAPI", "e2e": "E2E", "i18n": "i18n", "seo": "SEO", "ip": "IP", "tv": "TV",
    "iptv": "IPTV", "m3u": "M3U", "vless": "VLESS", "v2ray": "V2Ray", "v2rayn": "V2RayN", "v2rayng": "V2RayNG",
    "socks5": "SOCKS5", "socks4": "SOCKS4", "cncf": "CNCF", "vllm": "vLLM", "comfyui": "ComfyUI",
    "opentelemetry": "OpenTelemetry", "homeassistant": "Home Assistant", "ha": "HA", "hacs": "HACS",
    "threejs": "three.js", "ssr": "SSR", "ast": "AST", "wireguard": "WireGuard", "nextcloud": "Nextcloud",
    "dsh": "DSH", "csi": "CSI", "crd": "CRD", "crds": "CRDs", "oci": "OCI", "lsp": "LSP", "gpus": "GPUs", "llama": "Llama", "mlx": "MLX", "rl": "RL", "sse": "SSE", "cdn": "CDN", "vm": "VM",
    "vms": "VMs", "kvm": "KVM", "zk": "ZK", "tts": "TTS", "stt": "STT", "asr": "ASR", "wechat": "WeChat",
    "youtube": "YouTube", "tiktok": "TikTok", "deepseek": "DeepSeek", "openclaw": "OpenClaw", "npm": "npm",
}

_SMALL = {"and", "of", "for", "the", "to", "in", "on", "with"}
TOKEN_PATTERN = r"(?u)\b[a-zA-Z][a-zA-Z0-9+#]*[a-zA-Z0-9+#]\b"
_TOKEN = re.compile(TOKEN_PATTERN)
_BREAK = re.compile(r"[.!?;:,()\[\]{}\n|/\\\"<>]+")

#: Writing systems the English embedding model cannot read. A cluster mostly
#: in one of them is about a language, not a topic, and is dissolved.
_SCRIPTS = (
    ("Japanese", re.compile(r"[぀-ヿ]")),
    ("Korean", re.compile(r"[가-힯]")),
    ("Chinese", re.compile(r"[㐀-鿿]")),
    ("Russian", re.compile(r"[Ѐ-ӿ]")),
)


def _stopset() -> frozenset[str]:
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

    return frozenset(ENGLISH_STOP_WORDS) | GENERIC_WORDS | FOREIGN_STOPWORDS


_STOP: frozenset[str] | None = None


def analyze(doc: str) -> list[str]:
    """Words and adjacent two-word phrases, stopwords removed. A phrase is
    only formed from words that sit next to each other in the text, so
    removing a stopword between them cannot invent one."""
    global _STOP
    if _STOP is None:
        _STOP = _stopset()
    out: list[str] = []
    for chunk in _BREAK.split(doc.lower()):
        prev = None
        for tok in _TOKEN.findall(chunk):
            if tok in _STOP:
                prev = None
                continue
            out.append(tok)
            if prev and prev != tok:
                out.append(f"{prev} {tok}")
            prev = tok
    return out


@dataclass
class ClusterWords:
    terms: list[str]       # most distinctive first
    scores: list[float]
    support: list[float]   # share of members that use each term
    members: list[np.ndarray] = field(default_factory=list)  # which members use each term (bool per member)


def ctfidf(docs: list[str], labels: np.ndarray, top: int = 20) -> dict[int, ClusterWords]:
    """Distinctive words and two-word phrases per cluster (BERTopic's c-TF-IDF
    over per-repo counts), keeping only terms that a fair share of members use."""
    from sklearn.feature_extraction.text import CountVectorizer

    labels = np.asarray(labels)
    mask = labels >= 0
    if mask.sum() == 0:
        return {}
    n = len(docs)
    vec = CountVectorizer(binary=True, analyzer=analyze, min_df=max(2, int(n * 0.002)), max_df=0.3)
    try:
        D = vec.fit_transform(docs).tocsc()
    except ValueError:  # empty vocabulary
        return {}
    vocab = np.array(vec.get_feature_names_out())
    clusters = [int(c) for c in np.unique(labels[mask])]
    rows_of = {c: np.where(labels == c)[0] for c in clusters}
    # Rows: clusters; values: how many members use the term.
    counts = np.vstack([np.asarray(D[rows_of[c]].sum(axis=0)).ravel() for c in clusters]).astype(float)
    sizes = np.array([len(rows_of[c]) for c in clusters], dtype=float)
    tf = counts / np.maximum(counts.sum(axis=1, keepdims=True), 1.0)
    total = counts.sum(axis=0)
    avg_words = counts.sum() / len(clusters)
    idf = np.log1p(avg_words / np.maximum(total, 1.0))
    W = tf * idf
    out: dict[int, ClusterWords] = {}
    for row, c in enumerate(clusters):
        share = counts[row] / sizes[row]
        # A name word should be used by at least 10% of members (and 3 repos).
        ok = (share >= 0.10) & (counts[row] >= min(3, sizes[row]))
        scores = np.where(ok, W[row], 0.0)
        order = np.argsort(-scores)[: top * 3]
        sub = D[rows_of[c]]
        words = ClusterWords([], [], [])
        for j in order:
            if scores[j] <= 0:
                break
            words.terms.append(str(vocab[j]))
            words.scores.append(float(scores[j]))
            words.support.append(float(share[j]))
            words.members.append(np.asarray(sub[:, j].todense()).ravel() > 0)
        out[c] = _dedupe_terms(words, top)
    return out


def _stem(w: str) -> str:
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("es", ""), ("s", "")):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[: -len(suffix)] + repl
    return w


def _same_word(a: str, b: str) -> bool:
    if a == b or _stem(a) == _stem(b):
        return True
    short, long_ = sorted((a, b), key=len)
    # "message" / "messaging": a long common start covering most of the shorter word.
    common = len(next((short[:i] for i in range(len(short), 0, -1) if long_.startswith(short[:i])), ""))
    if common >= 6 and common >= 0.8 * len(short):
        return True
    # "nest" / "nestjs", "kube" / "kubernetes": a long shared start is the same name;
    # "tv" / "iptv": a word that ends with another names the same thing.
    return (len(short) >= 4 and long_.startswith(short)) or (len(short) >= 2 and long_.endswith(short))


def _phrase_for(a: str, b: str, terms: list[str]) -> str | None:
    """A kept two-word term made of exactly these two words, in either order."""
    want = {_stem(a), _stem(b)}
    if len(want) < 2 or " " in a or " " in b:
        return None
    for t in terms:
        parts = t.split()
        if len(parts) == 2 and {_stem(p) for p in parts} == want:
            return t
    return None


def _overlaps(a: str, b: str) -> bool:
    """True when two terms say the same thing: a shared word (allowing plurals),
    or the same letters with the space removed ('home assistant' / 'homeassistant')."""
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    return any(_same_word(x, y) for x in a.split() for y in b.split())


def _dedupe_terms(words: ClusterWords, top: int) -> ClusterWords:
    """Drop a term that repeats a kept one with about the same members
    ('agent' after 'agents', 'kubernetes' after 'kubernetes operator')."""
    keep = ClusterWords([], [], [], [])
    for t, s, p, m in zip(words.terms, words.scores, words.support, words.members):
        dup = False
        for n, (kt, km) in enumerate(zip(keep.terms, keep.members)):
            if _overlaps(t, kt):
                inter = np.logical_and(m, km).sum()
                union = np.logical_or(m, km).sum() or 1
                if inter / union >= 0.6:
                    dup = True
                    # Most members who say "window" say "window manager": keep the phrase.
                    if " " in t and " " not in kt:
                        keep.terms[n], keep.members[n] = t, np.logical_or(m, km)
                    break
        if dup:
            continue
        keep.terms.append(t)
        keep.scores.append(s)
        keep.support.append(p)
        keep.members.append(m)
        if len(keep.terms) >= top:
            break
    return keep


def display_word(word: str) -> str:
    w = word.lower()
    if w in DISPLAY:
        return DISPLAY[w]
    if w in _SMALL:
        return w
    return w[:1].upper() + w[1:]


def display_term(term: str) -> str:
    return " ".join(display_word(w) for w in term.split())


def _jaccard(a: np.ndarray, b: np.ndarray) -> float:
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def _plural(word: str) -> str:
    shown = display_word(word)
    if shown.endswith("s") and not shown.endswith("ss"):
        return shown
    if shown.isupper() or (word.lower() in DISPLAY and shown != word.capitalize()):
        return shown + "s"           # VPN -> VPNs, SDK -> SDKs
    if re.search(r"[^aeiou]y$", shown):
        return shown[:-1] + "ies"    # proxy -> proxies
    if re.search(r"(s|x|z|ch|sh)$", shown):
        return shown + "es"
    return shown + "s"


def display_name(term: str) -> str:
    """Title-case a term; a final kind-of-thing noun goes plural."""
    words = term.split()
    last = words[-1].lower()
    if _stem(last) in KIND_NOUNS or last in KIND_NOUNS:
        base = _stem(last) if _stem(last) in KIND_NOUNS else last
        return " ".join([display_word(w) for w in words[:-1]] + [_plural(base)])
    return display_term(term)


#: Words ending like adjectives ("interactive", "encrypted", "financial")
#: describe a thing rather than name it, so they do not stand alone in a name.
_ADJECTIVE = re.compile(r"(ive|ed|ous|ful|able|ible|al|less|ish)$")
_NOT_ADJECTIVE = frozenset("""
terminal portal signal journal manual metal crystal animal hospital capital festival rental proposal
tutorial arsenal pedal medal kernel speed seed feed embed bed red shed proxied
""".split())


def _adjective(word: str) -> bool:
    return bool(_ADJECTIVE.search(word)) and word not in _NOT_ADJECTIVE and word not in DISPLAY


def _strong_word(word: str) -> bool:
    return word not in FILLER and _stem(word) not in FILLER and not _adjective(word)


def _nameable(term: str) -> bool:
    """A term can name a domain on its own if it is a strong word, or a
    phrase with at least one strong word in it ("File Manager")."""
    parts = term.split()
    if len(parts) == 1:
        return _strong_word(parts[0])
    return any(p not in EMPTY and _stem(p) not in EMPTY for p in parts)


@dataclass
class NameChoice:
    name: str
    coverage: float   # share of members the name describes
    score: float


def name_choices(words: ClusterWords) -> list[NameChoice]:
    """Possible names, best first.

    One strong word or phrase wins when it covers the cluster ("Kubernetes",
    "Home Assistant"). A pair "A and B" is offered only when both words are
    strong, they appear together in the same repos (so they are related), and
    each adds members the other misses ("Proxies and VPNs"). Filler words never
    stand alone or as half of a pair."""
    terms = words.terms
    if not terms:
        return []
    top = words.scores[0] or 1.0
    k = min(10, len(terms))
    out: list[NameChoice] = []
    singles: list[int] = []
    for i in range(k):
        if not _nameable(terms[i]):
            continue
        cov = words.support[i]
        dist = words.scores[i] / top
        bonus = 1.15 if " " in terms[i] else 1.0   # a phrase is more specific than a word
        out.append(NameChoice(display_name(terms[i]), cov, cov * math.sqrt(dist) * bonus))
        if " " not in terms[i]:
            singles.append(i)
    # A phrase that contains a strong single word and is used by at least half
    # as many members is the more specific name ("Agent Skills" over "Skills").
    for i in range(k):
        if " " not in terms[i] or not _nameable(terms[i]):
            continue
        for c in list(out):
            head = c.name.lower()
            if " " in head or " and " in head:
                continue
            j = next((j for j in singles if display_name(terms[j]).lower() == head), None)
            if j is not None and _overlaps(terms[i], terms[j]) and words.support[i] >= 0.5 * words.support[j]:
                out.append(NameChoice(display_name(terms[i]), words.support[j], c.score * 1.01))
    for a in range(min(4, len(singles))):
        for b in range(a + 1, min(4, len(singles))):
            i, j = singles[a], singles[b]
            if _overlaps(terms[i], terms[j]):
                continue
            si, sj = words.support[i], words.support[j]
            mi, mj = words.members[i], words.members[j]
            if min(mi.sum(), mj.sum()) < 4:
                continue  # too few repos to call it a pair
            union = float(np.logical_or(mi, mj).mean())
            # Both strong, seen together in the same repos (related), and each
            # describing members the other misses (otherwise one word is enough).
            if min(si, sj) < 0.25 or _jaccard(mi, mj) < 0.35 or union - max(si, sj) < 0.1:
                continue
            dist = (words.scores[i] + words.scores[j]) / (2 * top)
            phrase = _phrase_for(terms[i], terms[j], terms)
            name = display_name(phrase) if phrase else f"{display_name(terms[i])} and {display_name(terms[j])}"
            out.append(NameChoice(name, union, 0.9 * union * math.sqrt(dist)))
    out.sort(key=lambda c: -c.score)
    seen: set[str] = set()
    unique = []
    for c in out:
        if c.name.lower() not in seen:
            seen.add(c.name.lower())
            unique.append(c)
    return unique


def name_candidates(words: ClusterWords) -> list[str]:
    return [c.name for c in name_choices(words)]


def clarity(words: ClusterWords) -> float:
    """How much of a cluster its best name describes (0..1). Low means the
    cluster has no clear subject and should be split or dissolved."""
    choices = name_choices(words)
    return choices[0].coverage if choices else 0.0


def sibling_terms(docs: list[str], labels: np.ndarray, family: list[int], head: str,
                  min_support: float = 0.3) -> dict[int, list[str]]:
    """For clusters that would all carry the same name ("AI Agents"), the
    terms that set each apart from its siblings, from c-TF-IDF computed
    within the family only. A term must be used by ``min_support`` of the
    cluster's repos and must not repeat the shared name."""
    idx = np.where(np.isin(labels, family))[0]
    local = ctfidf([docs[i] for i in idx], labels[idx], top=15)
    head_words = [w for w in head.lower().replace(":", " ").split() if w != "and"]
    out: dict[int, list[str]] = {}
    for c in family:
        w = local.get(c)
        terms = []
        if w:
            for t, sup in zip(w.terms, w.support):
                if sup < min_support or not _nameable(t) or any(_overlaps(t, h) for h in head_words):
                    continue
                terms.append(t)
        out[c] = terms
    return out


def make_name(words: ClusterWords, taken: set[str]) -> str:
    """The cluster's best name not already used (``taken`` holds lowercase names)."""
    return first_free(name_candidates(words), taken)


def first_free(candidates: list[str], taken: set[str]) -> str:
    """The first candidate not already used; marks it taken."""
    candidates = candidates or ["Miscellaneous Projects"]
    for name in candidates:
        if name.lower() not in taken:
            taken.add(name.lower())
            return name
    return _unique(candidates[0], taken)


def _unique(name: str, taken: set[str]) -> str:
    base, n = name, 2
    while name.lower() in taken:
        name = f"{base} {n}"
        n += 1
    taken.add(name.lower())
    return name


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "domain"


def unique_slug(name: str, taken: set[str]) -> str:
    base = slugify(name)
    slug, n = base, 2
    while slug in taken:
        slug = f"{base}-{n}"
        n += 1
    taken.add(slug)
    return slug


def _blurb_term(term: str) -> str:
    shown = display_term(term)
    # Keep proper nouns and acronyms as displayed, ordinary words in lower case.
    return " ".join(d if d != w.capitalize() else w for d, w in zip(shown.split(), term.split()))


def make_blurb(words: ClusterWords) -> str:
    picks: list[str] = []
    for t in words.terms:
        if len(picks) >= 4:
            break
        if any(_overlaps(t, p) for p in picks):
            continue
        picks.append(t)
    shown = [_blurb_term(p) for p in picks]
    if not shown:
        return "Projects that share no clear subject."
    if len(shown) == 1:
        return f"Projects about {shown[0]}."
    return f"Projects about {', '.join(shown[:-1])} and {shown[-1]}."


def coherence(words: ClusterWords) -> float:
    """Share of members using the top keyword: a rough sign of how topical a cluster is."""
    return words.support[0] if words.support else 0.0


def script_of(text: str | None, min_chars: int = 20) -> str | None:
    """The non-Latin writing system a text is mostly in, if any."""
    if not text:
        return None
    sample = text[:3000]
    latin = len(re.findall(r"[A-Za-z]", sample))
    best, best_n = None, 0
    for name, pattern in _SCRIPTS:
        n = len(pattern.findall(sample))
        if name == "Chinese" and best == "Japanese" and best_n >= 5:
            continue  # Japanese text uses Chinese characters too
        if n > best_n:
            best, best_n = name, n
    # CJK characters carry about a word each; Latin letters about a fifth of one.
    if best and best_n >= min_chars and best_n * (1 if best != "Russian" else 0.2) >= latin * 0.2:
        return best
    return None


def entropy_bits(sizes: list[int]) -> float:
    total = sum(sizes)
    return -sum((s / total) * math.log2(s / total) for s in sizes if s) if total else 0.0

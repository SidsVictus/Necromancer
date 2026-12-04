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
""".split())

#: Broad words that are fine inside a phrase ("data pipeline") but say little
#: as one half of a name ("Compiler and Data").
WEAK_ALONE = frozenset("""
data file files client clients server servers model models engine engines platform system systems manager
string strings rules analysis configuration resources generation progressive dimensions management content
information web online tool level binary chain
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
    "dsh": "DSH", "llama": "Llama", "mlx": "MLX", "rl": "RL", "sse": "SSE", "cdn": "CDN", "vm": "VM",
    "vms": "VMs", "kvm": "KVM", "zk": "ZK", "tts": "TTS", "stt": "STT", "asr": "ASR", "wechat": "WeChat",
    "youtube": "YouTube", "tiktok": "TikTok", "deepseek": "DeepSeek", "openclaw": "OpenClaw", "npm": "npm",
}

_SMALL = {"and", "of", "for", "the", "to", "in", "on", "with"}
TOKEN_PATTERN = r"(?u)\b[a-zA-Z][a-zA-Z0-9+#]*[a-zA-Z0-9+#]\b"
_TOKEN = re.compile(TOKEN_PATTERN)
_BREAK = re.compile(r"[.!?;:,()\[\]{}\n|/\\\"<>]+")

#: Writing systems the English embedding model cannot read. Repos written in
#: them get grouped by script, not topic, and the name should say so.
_SCRIPTS = (
    ("Japanese", re.compile(r"[぀-ヿ]")),
    ("Korean", re.compile(r"[가-힯]")),
    ("Chinese", re.compile(r"[㐀-鿿]")),
    ("Russian", re.compile(r"[Ѐ-ӿ]")),
)


def _stopset() -> frozenset[str]:
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS

    return frozenset(ENGLISH_STOP_WORDS) | GENERIC_WORDS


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
    script: str | None = None  # set when the cluster is grouped by writing system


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
    # "nest" / "nestjs", "kube" / "kubernetes": a long shared start is the same name.
    return len(short) >= 4 and long_.startswith(short)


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
    keep = ClusterWords([], [], [], [], words.script)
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


def name_candidates(words: ClusterWords) -> list[str]:
    """Possible names, best first. 2 to 4 words."""
    if words.script:
        return [f"{words.script}-Language Projects"]
    terms = words.terms
    if not terms:
        return []
    top = words.scores[0] or 1.0
    k = min(8, len(terms))
    scored: list[tuple[float, str]] = []
    # One phrase ("Home Assistant", "Music Player"): good when many members use it.
    for i in range(k):
        if " " in terms[i] and words.support[i] >= 0.25:
            scored.append((math.sqrt(words.support[i]) * words.scores[i] / top, display_term(terms[i])))
    # Two concepts ("Kubernetes and Helm"): rated by how many members at least one
    # of them describes, times how distinctive they are. A pair costs a little
    # more than a phrase, so a strong phrase wins.
    for i in range(min(3, k)):
        for j in range(k):
            if j == i or _overlaps(terms[i], terms[j]):
                continue
            if terms[i] in WEAK_ALONE or terms[j] in WEAK_ALONE:
                continue
            if len(terms[i].split()) + len(terms[j].split()) + 1 > 4:
                continue
            covered = float(np.logical_or(words.members[i], words.members[j]).mean())
            distinct = (words.scores[i] + words.scores[j]) / (2 * top)
            score = 0.8 * math.sqrt(covered) * distinct
            phrase = _phrase_for(terms[i], terms[j], terms)
            if phrase:  # "window" + "manager" -> "Window Manager"
                scored.append((score, display_term(phrase)))
            else:
                scored.append((score, f"{display_term(terms[i])} and {display_term(terms[j])}"))
    scored.sort(key=lambda t: -t[0])
    out = list(dict.fromkeys(name for _, name in scored))
    if not out:
        out.append(f"{display_term(terms[0])} Projects")
    return out


def make_name(words: ClusterWords, taken: set[str]) -> str:
    """The first candidate name not already used (``taken`` holds lowercase names)."""
    candidates = name_candidates(words) or ["Miscellaneous Projects"]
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
    if words.script:
        tail = f" Common words: {', '.join(shown)}." if shown else ""
        return (
            f"Projects described mostly in {words.script}. The embedding model reads English, "
            f"so these are grouped by language, not by topic.{tail}"
        )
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

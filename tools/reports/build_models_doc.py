"""Build docs/Necromancer Model Options.docx: every model the project could use for free.

All figures were read on 5 December 2026 from the pages listed at the end of the
document. Free tiers change often, so re-check before relying on any number.

Run: python tools/reports/build_models_doc.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_overnight_doc import Doc  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "docs" / "Necromancer Model Options.docx"

HOSTED = ["Model id", "Made by", "Size", "Licence", "Free limits", "Notes"]
HOSTED_W = [4.0, 2.2, 1.5, 2.9, 2.8, 3.2]
LOCAL = ["Model", "Made by", "Size", "Licence", "Notes"]
LOCAL_W = [5.2, 2.3, 1.5, 2.2, 5.4]


def write(doc: Doc):
    doc.title("Necromancer: model options",
              "Every model the project can use for free, by job. Checked on 5 December 2026.")

    # ------------------------------------------------------------------ 1
    doc.h1("1. The short version")
    doc.p("You asked for models that are open and completely free to use, because your laptop cannot run "
          "the big ones. That splits into two different questions, and it helps to keep them apart.")
    doc.bullets([
        "**Can your laptop run it?** This depends on the model's size, not on its licence. Your graphics card "
        "has 6 GB of memory (the archived notes say RTX 3050). A 120-billion-parameter model needs more than "
        "ten times that, whether it is open source or not. The 512 GB disk is not the limit.",
        "**Is it free to call?** Several companies host the big open models and let you call them for nothing, "
        "inside daily limits. That is how the project gets big-model quality without the hardware.",
        "**Small models are different.** Embedding, reranking and classifier models are 20 to 600 million "
        "parameters. Those run on your laptop today, with no key and no limit. The project already does this "
        "for embeddings.",
    ])
    doc.p("So the plan is: **big models over free hosted APIs, small models on the laptop.** My pick for each job:")
    doc.table(["Job", "First choice", "Back-up", "Why"], [
        ["Read and judge each project (the Archivist)",
         "NVIDIA NIM, one of the large open models there",
         "Groq `openai/gpt-oss-120b`, then OpenRouter `google/gemma-4-31b-it:free`",
         "NIM has no published daily cap, so 3,248 waiting projects take hours. Groq allows about 150 a day."],
        ["Name the 91 domains", "Groq `openai/gpt-oss-120b`", "Any model above",
         "91 short calls fit inside one day's free limit."],
        ["Embeddings (search, domains)", "`all-MiniLM-L6-v2`, already in use, on the laptop",
         "`bge-small-en-v1.5` or `nomic-embed-text-v1.5`", "Free, local, no limit. Worth a test on real searches."],
        ["Rerank search results (optional)", "`cross-encoder/ms-marco-MiniLM-L6-v2` on the laptop",
         "`gte-reranker-modernbert-base`", "Small, permissive, fast on a CPU."],
        ["Small local classifier (later)", "Logistic regression on the embeddings",
         "Fine-tune `ModernBERT-base`", "Needs your hand labels first."],
    ], [3.6, 4.2, 4.2, 4.6])
    doc.note("I have not picked the Archivist's exact model, and I should not: nobody knows which one is most "
             "accurate on this task until the benchmark has your labels. The benchmark command is ready for that. "
             "Nothing in the code or the settings was changed for this document.")
    doc.h3("Four things to know before choosing")
    doc.bullets([
        "**Cerebras is no longer free.** It is now a 5 dollar trial that needs a payment card and ends after 30 days.",
        "**GitHub Models was shut down** on 30 July 2026.",
        "**Groq dropped the Llama models from the free plan.** Three text models remain. Two blogs say the free "
        "limits fall to 10 requests a minute and 100 a day on 14 December 2026. Groq's own page does not say this "
        "yet, so treat it as a rumour, but plan for it.",
        "**The model used in September, Nemotron 3 Super, is gone** from NVIDIA's list. Its family has newer members.",
    ])

    # ------------------------------------------------------------------ 2
    doc.h1("2. What the licence words mean")
    doc.p("People use \"open source\" loosely for models. This document uses four labels, from most free to least.")
    doc.table(["Label used here", "What it means", "Examples"], [
        ["Open (Apache-2.0 or MIT)", "The weights can be downloaded and used for anything, including commercial "
         "work, with almost no conditions. This is what most people mean by an open source model.",
         "gpt-oss, Gemma 4, Qwen 3.8, GLM 5.3 Flash"],
        ["Open, own licence", "The weights can be downloaded, but the maker wrote its own terms. Usually fine for "
         "this project. Read the terms before building a business on it.",
         "Nemotron (OpenMDW 1.1), Kimi, MiniMax, Gemma 3"],
        ["Open weights, non-commercial", "Downloadable, but not for commercial use.", "Jina embeddings and rerankers"],
        ["Closed", "No download. You can only call the maker's API.", "Gemini"],
    ], [3.8, 8.6, 4.2])
    doc.p("For a hosted model the licence matters less than it sounds: you are calling someone's server, and "
          "their terms of use apply. The licence matters if the free hosting ends and you need to move the same "
          "model to another host. An open model can move. A closed one cannot.")

    # ------------------------------------------------------------------ 3
    doc.h1("3. The jobs, and what each one needs")
    doc.table(["Job", "Size of the work", "What the model must do", "Where it runs"], [
        ["A. The Archivist", "3,248 projects waiting. About 1,200 tokens in and 150 out for each.",
         "Follow a rubric, weigh evidence, answer in strict JSON. Quality matters most here.", "Hosted API"],
        ["B. Domain names", "91 short calls, repeated when domains are rebuilt.",
         "Turn a list of key words into a two-word name and one line.", "Hosted API"],
        ["C. Embeddings", "5,040 texts now, more later.", "Turn text into a vector that puts similar projects close.",
         "Laptop"],
        ["D. Reranking", "The top 30 results of each search.", "Score how well a result answers the query.", "Laptop"],
        ["E. Local classifier", "Later, past about 50,000 projects.", "Sort the easy cases so the big model only "
         "sees the hard ones.", "Laptop"],
        ["F. Second opinion", "The benchmark, and disputed labels.", "Be a different model family from job A, so "
         "the two do not share blind spots.", "Hosted API"],
    ], [2.8, 4.4, 6.6, 2.8])

    # ------------------------------------------------------------------ 4
    doc.h1("4. Hosted models you can call for free")
    doc.p("Sizes are parameter counts from Hugging Face. \"A\" in a name such as 550B-A55B means only that many "
          "parameters are active for each word, which is why a huge model can still answer quickly. RPM is "
          "requests a minute, RPD requests a day, TPM tokens a minute, TPD tokens a day.")

    doc.h2("4.1 NVIDIA NIM (build.nvidia.com)")
    doc.p("Free with an NVIDIA developer account, no card. NVIDIA does not publish the limit. Community reports "
          "say about 40 requests a minute across the whole account and no daily cap. NVIDIA's own FAQ says free "
          "access is for prototyping, research, development and testing only. The project already has a slot "
          "for this key. This is every text model the public model list returned.")
    doc.table(HOSTED, [
        ["nvidia/nemotron-3-ultra-550b-a55b", "NVIDIA", "560.5B", "Open, own licence (OpenMDW 1.1)", "About 40 RPM, unpublished",
         "The largest in the family. 1M token context."],
        ["nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA", "124.5B", "Open, own licence (OpenMDW 1.1)", "Same",
         "Closest successor to the model used in September. Also reads images."],
        ["nvidia/nemotron-3.5-lightning-30b-a3b", "NVIDIA", "31.6B", "Open, own licence (OpenMDW 1.1)", "Same", "Small and fast."],
        ["nvidia/nemotron-3-nano-omni-30b-a3b-reasoning", "NVIDIA", "33.0B", "Open, own licence (NVIDIA Open Model)", "Same",
         "Text, image, audio and video in."],
        ["nvidia/nemotron-3.5-bolt-e4b", "NVIDIA", "not public", "Open, own licence (OpenMDW 1.1)", "Same",
         "Tiny. A 4 GB build exists for local use."],
        ["moonshotai/kimi-k3.1-pro", "Moonshot AI", "2,780B", "Open, own licence", "Same",
         "The list marks it as supporting structured output and 1M context."],
        ["z-ai/glm-5.3-flash", "Z.ai (Zhipu)", "321.3B", "Open (MIT)", "Same", "Fully permissive and large."],
        ["thinkingmachines/inkling-2-small", "Thinking Machines", "594.1B", "Open (Apache-2.0)", "Same", "Fully permissive."],
        ["minimaxai/minimax-m3.1-flash", "MiniMax", "220.5B", "Open, own licence", "Same", ""],
        ["mistralai/mistral-large-4-1t-a52b", "Mistral AI", "about 1T", "Open, own licence", "Same",
         "Size taken from its name. Hugging Face did not report a count."],
        ["stepfun-ai/step-5-preview", "StepFun", "604.3B", "Open, own licence", "Same", "Preview."],
        ["poolside/laguna-xs-2.1", "Poolside", "33.4B", "Open, own licence (OpenMDW 1.1)", "Same", "Built for writing code."],
        ["google/gemma-3-12b-it", "Google", "12.2B", "Open, own licence (Gemma)", "Same", "Older and small."],
        ["google/gemma-3-4b-it", "Google", "4.3B", "Open, own licence (Gemma)", "Same", "Older and very small."],
    ], HOSTED_W)
    doc.note("NIM also hosts embedding models (nemotron-3.5-embed-1b and 8b, snowflake arctic-embed-l). The "
             "project does not need them: local embeddings are free and have no limit.")

    doc.h2("4.2 Groq")
    doc.p("Free, no card. These numbers are from Groq's own rate-limit page. Limits are counted for each model "
          "separately. The project already has a slot for this key.")
    doc.table(HOSTED, [
        ["openai/gpt-oss-120b", "OpenAI", "116.8B", "Open (Apache-2.0)", "30 RPM, 1,000 RPD, 8,000 TPM, 200,000 TPD",
         "131K context. About 150 projects a day at 1,350 tokens each."],
        ["openai/gpt-oss-20b", "OpenAI", "20.9B", "Open (Apache-2.0)", "Same", "Faster, weaker."],
        ["qwen/qwen3.8-27b", "Alibaba", "27.8B", "Open (Apache-2.0)", "Same", "Marked preview: may be removed at short notice."],
    ], HOSTED_W)
    doc.note("Llama 3.1 8B, Llama 3.3 70B, Muse Spark Open and MiniMax M2.7 are listed as Enterprise only. "
             "The rumoured cut on 14 December would bring each model down to about 100 projects a day.")

    doc.h2("4.3 Google AI Studio (Gemini API)")
    doc.p("Free, no card. Google's pricing page marks these as free of charge. Google does not publish the free "
          "limits for text models: your own are shown in AI Studio under Rate limit. On the free tier Google may "
          "use what you send to improve its products. The project only sends public READMEs, so that is acceptable.")
    doc.table(HOSTED, [
        ["Gemma 4 (31B, 26B-A4B, 12B, E4B, E2B)", "Google", "31.3B down to 5.1B", "Open (Apache-2.0)",
         "Free of charge, limits unpublished", "The open family. Check AI Studio for which sizes the API serves."],
        ["gemini-decision-1", "Google", "not public", "Closed", "200 RPM, 10,000 RPD, 50,000 TPM (official)",
         "Built for yes/no, categories and rubric scoring. Writes no text. Needs new code, see 6.1."],
        ["gemini-4-hydrogen", "Google", "not public", "Closed", "Free of charge, limits unpublished", "The newest free Gemini. 1M context."],
        ["gemini-3.8-flash", "Google", "not public", "Closed", "Blogs report 5 RPM and 20 RPD", "Too few a day for bulk work."],
        ["gemini-3.6-flash", "Google", "not public", "Closed", "Limits unpublished", "The one tried in September, when it kept failing at volume."],
        ["gemini-3.5-flash-lite, gemini-3.1-flash-lite, gemini-2.5-flash-lite", "Google", "not public", "Closed",
         "Blogs report 15 RPM and 500 RPD", "Smaller and cheaper Gemini models."],
        ["gemini-3-flash-preview", "Google", "not public", "Closed", "Limits unpublished", "Older preview."],
        ["gemini-embedding-2, gemini-embedding-001", "Google", "not public", "Closed", "Free of charge", "Hosted embeddings. Not needed."],
    ], HOSTED_W)

    doc.h2("4.4 OpenRouter")
    doc.p("Free models have ids ending in `:free`. From OpenRouter's own page: 20 requests a minute and 50 a day. "
          "The daily number rises to 1,000 after you have bought 10 credits once, which is not completely free. "
          "This is the full free list from its public API. The project already has a slot for this key.")
    doc.table(HOSTED, [
        ["google/gemma-4-31b-it:free", "Google", "31.3B", "Open (Apache-2.0)", "20 RPM, 50 RPD", "Supports JSON output. 262K context."],
        ["google/gemma-4-26b-a4b-it:free", "Google", "25.8B", "Open (Apache-2.0)", "Same", "Supports JSON output."],
        ["baidu/ernie-5.5-flash-preview:free", "Baidu", "299.6B", "Open (Apache-2.0)", "Same", "Supports JSON output. 1M context. Preview."],
        ["recursive/flint-v1.1:free", "Recursive", "39.8B", "Open (Apache-2.0)", "Same", "Supports JSON output. Released 2 December 2026."],
        ["nvidia/nemotron-3-ultra-550b-a55b:free", "NVIDIA", "560.5B", "Open, own licence (OpenMDW 1.1)", "Same", "No JSON mode flagged here."],
        ["nvidia/nemotron-3.5-super-vl:free", "NVIDIA", "124.5B", "Open, own licence (OpenMDW 1.1)", "Same", "Supports JSON output."],
        ["nvidia/nemotron-3.5-lightning:free", "NVIDIA", "31.6B", "Open, own licence (OpenMDW 1.1)", "Same", "No JSON mode flagged here."],
        ["nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free", "NVIDIA", "33.0B", "Open, own licence (NVIDIA Open Model)", "Same", "No JSON mode flagged here."],
        ["liquid/lfm-3-1.7b:free", "Liquid AI", "1.7B", "Open, own licence (LFM 1.0)", "Same", "Very small. Too weak for the Archivist."],
        ["particle-ai/particle-1:free", "Particle AI", "not public", "Closed, as far as I can tell", "Same", "No weights found."],
        ["scaledown/toolcall:free", "ScaleDown", "not public", "Unknown", "Same", "Made for tool calls."],
        ["stealth/tinsel-alpha", "Unnamed", "not public", "Unknown", "Same", "An unnamed test model. It can vanish any day."],
        ["openrouter/free", "OpenRouter", "varies", "varies", "Same", "Picks a random free model each call. Not for labelling: results would not be comparable."],
    ], HOSTED_W)

    doc.h2("4.5 Smaller or conditional free tiers")
    doc.table(["Provider", "What is free", "Models", "Verdict for this project"], [
        ["SambaNova", "20 RPM, 20 RPD, 200,000 TPD for each model (official)",
         "gpt-oss-120b (116.8B, Apache-2.0), gemma-4-31B-it (31.3B, Apache-2.0)",
         "Twenty calls a day. Only useful for the benchmark's second opinion."],
        ["Mistral, Experiment plan", "Free. Limits are shown only in your admin console. One community list says "
         "1 request a second and 1 billion tokens a month, which I could not confirm.",
         "Mistral's own models. Mistral says free-plan requests may be used for training.",
         "Possibly the largest free allowance of all. Worth creating an account to read the real numbers."],
        ["Cohere, trial key", "1,000 calls a month, 20 RPM (official)", "Command A, Command R, plus hosted embed and rerank",
         "Too few calls for the Archivist."],
        ["Cloudflare Workers AI", "10,000 neurons a day (official). A neuron is Cloudflare's unit of compute.",
         "A catalogue of open models", "A small daily budget. Not worth the extra setup."],
    ], [2.8, 5.2, 4.4, 4.2])

    doc.h2("4.6 Not free, or not usable here")
    doc.table(["Provider", "Status on 5 December 2026"], [
        ["Cerebras", "A 5 dollar trial credit. Needs a verified payment card. Expires after 30 days. Two models: "
         "gpt-oss-120b and qwen-3.8-27b. The project has a key slot for it, but it is no longer a free tier."],
        ["GitHub Models", "Retired on 30 July 2026."],
        ["Hugging Face Inference Providers", "Free accounts now get no monthly credits. Credits must be bought."],
        ["Ollama cloud", "Runs models on Ollama's servers. Its classification model needs a paid plan, and cloud "
         "models do not support structured output."],
        ["OpenCode Zen free models", "Free for a limited time (DeepSeek V4.1 Flash, Nemotron 3.5 Lightning, Flint 40B "
         "and others), but the free ones only work inside OpenCode itself, not from the project's pipeline."],
        ["Not checked", "Z.ai direct, ModelScope, SiliconFlow, OVHcloud AI Endpoints, LLM7, Kilo Code, Aion Labs. "
         "They appear on a community list of free APIs. I did not verify any of them."],
    ], [4.0, 12.6])

    # ------------------------------------------------------------------ 5
    doc.h1("5. Models that run on your laptop")
    doc.p("All of these download once from Hugging Face and then run with no key, no limit and no cost. "
          "Sizes are parameter counts. Anything under about 600M is comfortable on a 6 GB card, and the small "
          "ones run well on the processor alone.")

    doc.h2("5.1 Embeddings")
    doc.table(LOCAL, [
        ["sentence-transformers/all-MiniLM-L6-v2", "sentence-transformers", "23M", "Apache-2.0", "In use now. English. Reads about 256 tokens."],
        ["BAAI/bge-small-en-v1.5", "BAAI", "33M", "MIT", "Same size class, usually better at retrieval. Reads 512 tokens."],
        ["thenlper/gte-small", "Alibaba", "33M", "MIT", "Small English model."],
        ["intfloat/e5-small-v2", "Microsoft researchers", "33M", "MIT", "Small English model."],
        ["Snowflake/snowflake-arctic-embed-s", "Snowflake", "33M", "Apache-2.0", "Small English model."],
        ["ibm-granite/granite-embedding-small-english-r2", "IBM", "48M", "Apache-2.0", "Small, recent, long input."],
        ["minishlab/potion-base-8M", "Minish Lab", "8M", "MIT", "No neural pass at all. Extremely fast, less accurate."],
        ["sentence-transformers/all-mpnet-base-v2", "sentence-transformers", "109M", "Apache-2.0", "The larger sibling of the current model."],
        ["BAAI/bge-base-en-v1.5", "BAAI", "109M", "MIT", "Mid size English model."],
        ["nomic-ai/nomic-embed-text-v1.5", "Nomic AI", "137M", "Apache-2.0", "Reads 8,192 tokens, so far more of a README."],
        ["nomic-ai/modernbert-embed-base", "Nomic AI", "149M", "Apache-2.0", "Built on ModernBERT. Long input."],
        ["Alibaba-NLP/gte-base-en-v1.5", "Alibaba", "137M", "Apache-2.0", "Long input."],
        ["mixedbread-ai/mxbai-embed-large-v1", "Mixedbread", "335M", "Apache-2.0", "Large English model."],
        ["Qwen/Qwen3-Embedding-0.6B", "Alibaba", "596M", "Apache-2.0", "Many languages. The largest that is still comfortable."],
        ["intfloat/multilingual-e5-small", "Microsoft researchers", "118M", "MIT", "Many languages, small. Would read the Chinese READMEs."],
        ["sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", "sentence-transformers", "118M", "Apache-2.0", "Many languages, small."],
        ["Alibaba-NLP/gte-multilingual-base", "Alibaba", "305M", "Apache-2.0", "Many languages, long input."],
        ["Snowflake/snowflake-arctic-embed-m-v2.0", "Snowflake", "305M", "Apache-2.0", "Many languages."],
        ["BAAI/bge-m3", "BAAI", "568M", "MIT", "Many languages. Widely used. Size from its model card."],
        ["google/embeddinggemma-300m", "Google", "303M", "Gemma licence", "Good, but under Google's own terms."],
        ["jinaai/jina-embeddings-v3", "Jina AI", "572M", "CC-BY-NC-4.0", "Non-commercial only. Listed so you know to avoid it."],
    ], LOCAL_W)

    doc.h2("5.2 Rerankers")
    doc.table(LOCAL, [
        ["cross-encoder/ms-marco-MiniLM-L6-v2", "sentence-transformers", "23M", "Apache-2.0", "The standard small reranker. Fast on a processor."],
        ["cross-encoder/ms-marco-MiniLM-L12-v2", "sentence-transformers", "33M", "Apache-2.0", "A little slower and better."],
        ["mixedbread-ai/mxbai-rerank-xsmall-v1", "Mixedbread", "71M", "Apache-2.0", "Small."],
        ["hindsight-ai/hs-rerank-1", "Hindsight AI", "114M", "MIT", "New in October 2026 and already widely downloaded."],
        ["Horizon-Labs/multilingual-reranker-small", "Horizon Labs", "141M", "Apache-2.0", "New in October 2026. Many languages."],
        ["Alibaba-NLP/gte-reranker-modernbert-base", "Alibaba", "150M", "Apache-2.0", "Long input. Strong for its size."],
        ["BAAI/bge-reranker-base", "BAAI", "278M", "MIT", "Mid size."],
        ["Alibaba-NLP/gte-multilingual-reranker-base", "Alibaba", "306M", "Apache-2.0", "Many languages."],
        ["BAAI/bge-reranker-v2-m3", "BAAI", "568M", "Apache-2.0", "Many languages. Heavier."],
        ["Qwen/Qwen3-Reranker-0.6B", "Alibaba", "596M", "Apache-2.0", "Heavier. Needs the graphics card to be quick."],
        ["jinaai/jina-reranker-v3", "Jina AI", "597M", "CC-BY-NC-4.0", "Non-commercial only. Avoid."],
    ], LOCAL_W)

    doc.h2("5.3 Classifier bases")
    doc.table(LOCAL, [
        ["scikit-learn logistic regression", "open source library", "none", "BSD-3", "Trained on the embeddings you already have. Start here."],
        ["distilbert/distilbert-base-uncased", "Hugging Face", "67M", "Apache-2.0", "Small and quick to fine-tune."],
        ["answerdotai/ModernBERT-base", "Answer.AI and LightOn", "150M", "Apache-2.0", "Reads 8,192 tokens. The best base for README text."],
        ["answerdotai/ModernBERT-large", "Answer.AI and LightOn", "396M", "Apache-2.0", "Stronger, slower to train on 6 GB."],
        ["microsoft/deberta-v3-base", "Microsoft", "184M", "MIT", "A strong older base. Reads 512 tokens."],
        ["MoritzLaurer/deberta-v3-base-zeroshot-v2.0", "Moritz Laurer", "184M", "MIT", "Classifies with no training, from label descriptions."],
        ["knowledgator/gliclass-modern-base-v2.0-init", "Knowledgator", "151M", "Apache-2.0", "Classifies with no training. Long input."],
        ["facebook/bart-large-mnli", "Meta", "407M", "MIT", "The classic no-training classifier."],
    ], LOCAL_W)

    doc.h2("5.4 Small chat models, for completeness")
    doc.p("You said you cannot run an open model locally. For the big ones that is right. These small ones do fit "
          "in 6 GB when compressed to 4 bits, and each takes 2 to 6 GB of disk. I would not use them for the "
          "Archivist: they are noticeably weaker at weighing evidence, and the hosted big models are free.")
    doc.table(LOCAL, [
        ["google/gemma-4-E2B-it", "Google", "5.1B", "Apache-2.0", "The smallest Gemma 4."],
        ["google/gemma-4-E4B-it", "Google", "8.0B", "Apache-2.0", "Tight on 6 GB."],
        ["microsoft/Phi-4-mini-instruct", "Microsoft", "3.8B", "MIT", ""],
        ["ibm-granite/granite-4.0-micro", "IBM", "3.4B", "Apache-2.0", ""],
        ["HuggingFaceTB/SmolLM3-3B", "Hugging Face", "3.1B", "Apache-2.0", ""],
        ["Qwen/Qwen3-4B", "Alibaba", "4.0B", "Apache-2.0", ""],
        ["LiquidAI/LFM3-1.7B", "Liquid AI", "1.7B", "LFM 1.0 licence", "Very small."],
        ["nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-4GB", "NVIDIA", "not public", "OpenMDW 1.1", "Packaged to fit 4 GB."],
    ], LOCAL_W)

    # ------------------------------------------------------------------ 6
    doc.h1("6. What I would do")

    doc.h2("6.1 The Archivist")
    doc.p("The work waiting is 3,248 projects, about 4.4 million tokens in all. How long each free tier takes:")
    doc.table(["Where", "Limit that bites", "Projects a day", "Time for 3,248"], [
        ["NVIDIA NIM", "About 40 requests a minute, if the reports are right", "Thousands", "Hours, with retries"],
        ["Gemini Decision 1", "50,000 tokens a minute", "Up to 10,000", "Under two hours, verdict only"],
        ["Groq, one model", "200,000 tokens a day", "About 150", "About 22 days"],
        ["Groq, after the rumoured cut", "100 requests a day", "100", "About 33 days"],
        ["OpenRouter free", "50 requests a day", "50", "About 65 days"],
        ["SambaNova", "20 requests a day", "20", "Not practical"],
    ], [4.0, 5.6, 3.2, 3.8])
    doc.steps([
        "**Label the benchmark first.** 80 projects are drawn and waiting. Without labels, picking a model is a guess.",
        "**Benchmark four candidates on NIM**, one from each family: `nvidia/nemotron-3.5-super-vl-120b-a12b`, "
        "`z-ai/glm-5.3-flash`, `thinkingmachines/inkling-2-small` and `moonshotai/kimi-k3.1-pro`. Add Groq's "
        "`openai/gpt-oss-120b` as the fifth. All five are open.",
        "**Run the corpus on the winner through NIM**, with Groq's gpt-oss-120b as the fallback and OpenRouter's "
        "`google/gemma-4-31b-it:free` as the last resort. The provider chain in the code already works this way.",
        "**Keep a different family for the second opinion** (job F), so two models that agree are not just the same "
        "model twice.",
    ])
    doc.p("In `.env` that looks like this. Put in whichever model wins the benchmark:")
    doc.code("ARCHIVIST_PROVIDERS=nim,groq,openrouter\n"
             "ARCHIVIST_NIM_MODEL=<the benchmark winner>\n"
             "ARCHIVIST_GROQ_MODEL=openai/gpt-oss-120b\n"
             "ARCHIVIST_OPENROUTER_MODEL=google/gemma-4-31b-it:free")
    doc.note("About Gemini Decision 1: it is the only free model built for exactly this kind of judging, and its "
             "limits are the most generous on this list. Two catches. It is closed, and it returns a choice with "
             "no written reason, summary or audience, which the Archivist's prompt asks for. It also uses a "
             "different API from every other provider, so it needs a new provider type in the code. I have not "
             "built that. It could be a fast first pass or a blind second opinion. Say if you want it.")

    doc.h2("6.2 Domain names")
    doc.p("91 calls of a few hundred tokens. Groq's `openai/gpt-oss-120b` does the whole set in one sitting, inside "
          "one day's limit. The naming step that would use it is not built yet: names are automatic today.")

    doc.h2("6.3 Embeddings")
    doc.p("Stay on `all-MiniLM-L6-v2` until there is a reason to move. Two candidates are worth a real test, "
          "because the current model only reads about 256 tokens of each project:")
    doc.bullets([
        "`BAAI/bge-small-en-v1.5`: the same weight class, reads twice as much, usually retrieves better.",
        "`nomic-ai/nomic-embed-text-v1.5`: six times larger, reads 8,192 tokens, still easy for your laptop.",
        "`intfloat/multilingual-e5-small`, only if you want the roughly 7% of projects written in Chinese to be "
        "understood by their prose and not just their names and topics.",
    ])
    doc.p("Changing the model means re-embedding all 5,040 projects, which takes minutes, and rebuilding the domains.")

    doc.h2("6.4 Reranking and the local classifier")
    doc.p("Neither is needed yet. If search results need sharpening, add `cross-encoder/ms-marco-MiniLM-L6-v2` over "
          "the top 30 results. The local classifier only pays off past about 50,000 projects, and needs your "
          "labels to train on.")

    # ------------------------------------------------------------------ 7
    doc.h1("7. What I could not confirm")
    doc.bullets([
        "**NVIDIA's limit.** The 40 requests a minute figure is from community reports. NVIDIA shows your real "
        "limit at the top right of build.nvidia.com when you are signed in.",
        "**Gemini's free limits** for text models and for Gemma 4. Google only shows them inside AI Studio.",
        "**Groq's cut on 14 December.** It appears on two blogs and not on Groq's own page.",
        "**Mistral's free limits and model list.** Shown only in the admin console after sign-up.",
        "**Which model is most accurate for this task.** Only the benchmark can say.",
        "**Whether every model on a list works with your key.** Hosts add and remove free models without notice. "
        "The project's `tools/checks/check_providers.py` tests a key against a model before a long run.",
    ])
    doc.note("Free tiers on this list have changed several times since the summer. Read this document as a "
             "snapshot of 5 December 2026. The script that built it is `tools/reports/build_models_doc.py`.")

    # ------------------------------------------------------------------ 8
    doc.h1("8. Where the numbers came from")
    doc.table(["What", "Source, read on 5 December 2026"], [
        ["Groq limits and models", "console.groq.com/docs/rate-limits and console.groq.com/docs/models"],
        ["Cerebras trial terms", "inference-docs.cerebras.ai/support/rate-limits and /models/overview"],
        ["Gemini free models", "ai.google.dev/gemini-api/docs/pricing and /rate-limits"],
        ["NVIDIA model list", "integrate.api.nvidia.com/v1/models (public list)"],
        ["NVIDIA terms of free use", "docs.api.nvidia.com/nim/docs/product (FAQ)"],
        ["OpenRouter free models and limits", "openrouter.ai/api/v1/models and openrouter.ai/docs/api/reference/limits"],
        ["SambaNova limits", "docs.sambanova.ai/docs/en/models/rate-limits"],
        ["Cohere trial limits", "docs.cohere.com/docs/rate-limits"],
        ["Cloudflare free allowance", "developers.cloudflare.com/workers-ai/platform/pricing"],
        ["Hugging Face credits", "huggingface.co/docs/inference-providers/pricing"],
        ["GitHub Models retirement", "docs.github.com, GitHub Models page"],
        ["OpenCode Zen free models", "opencode.ai/docs/zen"],
        ["Ollama cloud", "docs.ollama.com/cloud"],
        ["Sizes and licences", "The Hugging Face page of each model (huggingface.co/api/models/...)"],
        ["Unofficial figures (NIM 40 RPM, Gemini readings, Groq cut, Mistral)", "Third-party blogs and community lists. "
         "Marked as unconfirmed wherever they are used."],
    ], [5.6, 11.0])


def build():
    doc = Doc()
    write(doc)
    doc.save(OUT)
    print("wrote", OUT)


if __name__ == "__main__":
    build()

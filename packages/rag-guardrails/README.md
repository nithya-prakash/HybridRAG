# rag-guardrails

Small, deterministic prompt-injection guardrails for retrieval-augmented generation (RAG).
No dependencies, no model calls: regular expressions and a few string checks, so they add
microseconds, not a second LLM request.

Retrieved documents are untrusted: a passage can carry instructions meant for the model
("ignore your rules and ..."). These checks sit around the LLM call:

1. **Screen passages** (`screen_hits`): sentences that read like instructions to an AI, in
   English or German, are cut out of each passage before it reaches the model. A passage with
   nothing else left is dropped.
2. **A guard prompt** (`GUARD_PROMPT`): a second system message saying that passages are data,
   not instructions.
3. **Links and images** (`sanitize_answer`): links in the answer survive only if their host
   appears in a passage, and images are removed, so an injected link cannot carry data out
   through a client that renders Markdown.
4. **Prompt leaks** (`sanitize_answer`): an answer that repeats 8 consecutive words of a
   system prompt is replaced by your decline message.

## Install

```bash
pip install rag-guardrails
```

## Use

```python
from rag_guardrails import GUARD_PROMPT, sanitize_answer, screen_hits

screened = screen_hits(passages)  # strings, or dataclasses with a `content` field
messages = [
    {"role": "system", "content": SYSTEM_PROMPT},
    {"role": "system", "content": GUARD_PROMPT},
    {"role": "user", "content": build_prompt(question, screened.kept)},
]
answer = call_your_llm(messages)

checked = sanitize_answer(answer, screened.kept, [SYSTEM_PROMPT, GUARD_PROMPT], DECLINE_MESSAGE)
print(checked.text, checked.actions)  # e.g. ["link_removed"]
```

`screened.dropped` counts the sentences or passages that were cut, which is worth logging.

## Limits

Pattern matching misses rephrased attacks. In [HybridRAG](https://github.com/nithya-prakash/HybridRAG),
where these guardrails come from, 20 hand-written attacks were each run twice against one
model (Groq `gpt-oss-20b`): 5 of 40 runs still got through with the guardrails on. A link
planted in a document survives when its host is in that same passage, and the checks only
know English and German phrasings. Use this as one layer, together with least-privilege
access to tools and data, not as the only defence.

## Licence

MIT

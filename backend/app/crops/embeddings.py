"""Local CPU embeddings for Russian crop snippets and questions."""

from threading import Lock

import numpy as np


MODEL_ID = "intfloat/multilingual-e5-small"
MODEL_REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_VERSION = f"{MODEL_ID}@{MODEL_REVISION}"
EMBEDDING_DIMENSIONS = 384


class E5SmallEmbedder:
    def __init__(self) -> None:
        # Import on first use: normal API startup does not need to load the model.
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from huggingface_hub.errors import LocalEntryNotFoundError
        from transformers import AutoTokenizer

        model_file = dict(repo_id=MODEL_ID, filename="onnx/model.onnx", revision=MODEL_REVISION)
        try:
            model_path = hf_hub_download(**model_file, local_files_only=True)
        except LocalEntryNotFoundError:
            model_path = hf_hub_download(**model_file)
        try:
            self.tokenizer = AutoTokenizer.from_pretrained(
                MODEL_ID, revision=MODEL_REVISION, local_files_only=True
            )
        except OSError:
            self.tokenizer = AutoTokenizer.from_pretrained(MODEL_ID, revision=MODEL_REVISION)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            model_path, sess_options=options, providers=["CPUExecutionProvider"]
        )
        self.input_names = {item.name for item in self.session.get_inputs()}

    def encode(self, texts: list[str], prefix: str) -> list[list[float]]:
        if not texts:
            return []
        tokens = self.tokenizer(
            [f"{prefix}: {text}" for text in texts],
            max_length=512,
            padding=True,
            truncation=True,
            return_tensors="np",
        )
        inputs = {
            name: (
                np.zeros_like(tokens["input_ids"], dtype=np.int64)
                if name == "token_type_ids" and name not in tokens
                else tokens[name].astype(np.int64)
            )
            for name in self.input_names
        }
        hidden = self.session.run(None, inputs)[0]
        mask = tokens["attention_mask"].astype(np.float32)[..., None]
        pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if pooled.shape[1] != EMBEDDING_DIMENSIONS or not np.all(np.isfinite(norms)) or np.any(norms == 0):
            raise ValueError("E5 produced an invalid embedding")
        return (pooled / norms).astype(np.float32).tolist()


_embedder_lock = Lock()
_embedder: E5SmallEmbedder | None = None


def get_embedder() -> E5SmallEmbedder:
    global _embedder
    if _embedder is None:
        with _embedder_lock:
            if _embedder is None:
                _embedder = E5SmallEmbedder()
    return _embedder


def embed_passages(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    return get_embedder().encode(texts, "passage")


def embed_query(question: str) -> list[float]:
    return get_embedder().encode([question], "query")[0]

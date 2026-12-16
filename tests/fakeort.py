"""A stand-in for the onnxruntime module (embed_device.Engine takes it as `ort`): providers to choose from,
sessions that fail to start, drift from the CPU, run out of memory above a batch size, or lose the device
after some runs. Its "model" looks each token up in a fixed table, so padding never changes a vector."""
import time

import numpy as np

CPU = "CPUExecutionProvider"
DIM = 384


class _Input:
    def __init__(self, name):
        self.name = name


class SessionOptions:
    pass


class GraphOptimizationLevel:
    ORT_ENABLE_ALL = 99


class ExecutionMode:
    ORT_SEQUENTIAL = 0


class FakeSession:
    def __init__(self, ort, provider, options):
        self.ort, self.provider, self.options = ort, provider, options
        self.count = 0

    def get_providers(self):
        return [self.provider] if self.provider == CPU else [self.provider, CPU]

    def get_inputs(self):
        return [_Input("input_ids"), _Input("attention_mask"), _Input("token_type_ids")]

    def run(self, _names, feed):
        ids = feed["input_ids"]
        ort, provider = self.ort, self.provider
        ort.runs.append((provider, ids.shape))
        limit = ort.oom_over.get(provider)
        if limit is not None and ids.shape[0] > limit:
            raise RuntimeError("Failed to allocate memory for requested buffer of size 123456")
        self.count += 1
        if ort.slow.get(provider):
            time.sleep(ort.slow[provider])
        dies = ort.die_after.get(provider)
        if dies is not None and self.count > dies:
            raise RuntimeError("D3D12 device removed: DXGI_ERROR_DEVICE_REMOVED")
        hidden = ort.table[ids % len(ort.table)]
        drift = ort.drift.get(provider)
        if drift:
            hidden = hidden + drift * ort.noise[ids % len(ort.noise)]
        return [hidden.astype(np.float32)]


class FakeOrt:
    __version__ = "9.9.9-fake"
    SessionOptions = SessionOptions
    GraphOptimizationLevel = GraphOptimizationLevel
    ExecutionMode = ExecutionMode

    def __init__(self, providers=(CPU,), broken=(), drift=None, oom_over=None, die_after=None, slow=None):
        self.providers = list(providers)
        self.slow = dict(slow or {})  # provider -> seconds each run takes
        self.broken = set(broken)
        self.drift = dict(drift or {})
        self.oom_over = dict(oom_over or {})
        self.die_after = dict(die_after or {})
        self.runs: list[tuple[str, tuple]] = []
        self.created: list[tuple[str, object]] = []
        rng = np.random.default_rng(7)
        self.table = rng.standard_normal((997, DIM)).astype(np.float32)
        self.noise = rng.standard_normal((997, DIM)).astype(np.float32)

    def get_available_providers(self):
        return list(self.providers)

    def InferenceSession(self, path, options, providers):  # noqa: N802 (onnxruntime's name)
        provider = providers[0]
        if provider in self.broken or provider not in self.providers:
            raise RuntimeError(f"{provider}: could not create a session")
        self.created.append((provider, options))
        return FakeSession(self, provider, options)


class _Encoding:
    def __init__(self, ids):
        self.ids = ids


class FakeTokenizer:
    """Words to ids by a fixed sum of their letters, <s> 0 and </s> 2 around, at most 512."""

    def encode_batch(self, texts):
        out = []
        for text in texts:
            ids = [10 + sum(map(ord, word)) % 980 for word in str(text).split()][:510]
            out.append(_Encoding([0, *ids, 2]))
        return out

    def token_to_id(self, token):
        return 1 if token == "<pad>" else None


# --- a real ONNX file without the onnx package: hand-encoded protobuf --------------------------

def _varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _field(number: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    data = value.encode() if isinstance(value, str) else bytes(value)
    return _varint(number << 3 | 2) + _varint(len(data)) + data


def _value_info(name: str, elem: int, dims) -> bytes:
    shape = b"".join(_field(1, _field(2, d) if isinstance(d, str) else _field(1, d)) for d in dims)
    tensor = _field(1, elem) + _field(2, shape)
    return _field(1, name) + _field(2, _field(1, tensor))


def tiny_model(path, vocab: int = 1000, dim: int = DIM, seed: int = 3) -> None:
    """An ONNX model shaped like e5's: input_ids, attention_mask, token_type_ids (int64, [batch, sequence]) in,
    last_hidden_state = Gather(table, input_ids) out. Only the plumbing is real: it means nothing."""
    table = np.random.default_rng(seed).standard_normal((vocab, dim)).astype("<f4")
    tensor = _field(1, vocab) + _field(1, dim) + _field(2, 1) + _field(8, "table") + _field(9, table.tobytes())
    node = _field(1, "table") + _field(1, "input_ids") + _field(2, "last_hidden_state") + _field(3, "lookup") + _field(4, "Gather")
    graph = (_field(1, node) + _field(2, "tiny") + _field(5, tensor)
             + b"".join(_field(11, _value_info(n, 7, ["batch", "sequence"]))
                        for n in ("input_ids", "attention_mask", "token_type_ids"))
             + _field(12, _value_info("last_hidden_state", 1, ["batch", "sequence", dim])))
    model = _field(1, 8) + _field(2, "askdb-test") + _field(7, graph) + _field(8, _field(1, "") + _field(2, 13))
    with open(path, "wb") as file:
        file.write(model)

"""Deep visual Re-ID embedding extractor running ONNX models."""

import os
import logging
from collections.abc import Sequence
from typing import Any, Optional, Tuple
import cv2
import numpy as np

_IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
_IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

from intelligent_tracker.onnx_session_pool import (
    get_shared_onnx_session,
    resolve_execution_providers,
)
from intelligent_tracker.reid.base import BaseFeatureExtractor
from intelligent_tracker.reid.color import ColorHistogramExtractor

logger = logging.getLogger(__name__)

try:
    import onnxruntime as ort
    _HAS_ONNX = True
except ImportError:
    ort = None
    _HAS_ONNX = False


class OnnxReIDExtractor(BaseFeatureExtractor):
    """Deep visual Re-ID embedding extractor running ONNX models (e.g. OSNet, MobileNetV3).

    Supports automatic multi-platform execution provider cascade:
    CUDA -> DirectML (Windows) -> OpenVINO -> CoreML (macOS) -> CPU.
    """

    def __init__(
        self,
        model_path: Optional[str] = None,
        input_size: Tuple[int, int] = (128, 256),
        embedding_dim: int = 512,
        fallback_to_color: bool = True,
        intra_op_num_threads: Optional[int] = None,
        inter_op_num_threads: Optional[int] = None,
    ):
        """
        :param model_path: Path to ONNX model file. If None or not found, tries default search paths.
        :param input_size: (width, height) expected by model. Default: (128, 256) (standard person Re-ID).
        :param embedding_dim: Feature vector dimension.
        :param fallback_to_color: If True, falls back to ColorHistogramExtractor if model fails to load.
        """
        self.input_width, self.input_height = input_size
        self._dim = embedding_dim
        self.fallback_to_color = fallback_to_color
        self._fallback_extractor = ColorHistogramExtractor() if fallback_to_color else None
        self._intra_op_num_threads = intra_op_num_threads
        self._inter_op_num_threads = inter_op_num_threads

        self.session: Any = None
        self.input_name: Optional[str] = None
        self.output_name: Optional[str] = None
        self.execution_provider = "None"

        # Search candidate model paths
        resolved_path = self._resolve_model_path(model_path)
        if resolved_path and os.path.isfile(resolved_path) and _HAS_ONNX:
            self._init_session(resolved_path)
        else:
            if not fallback_to_color:
                raise RuntimeError(
                    f"ONNX model not found at '{model_path}' and fallback_to_color is disabled."
                )
            print("[WARN] ONNX Re-ID model not found. Using lightweight ColorHistogramExtractor fallback.")

    @property
    def embedding_dim(self) -> int:
        if self.session is not None:
            return self._dim
        return self._fallback_extractor.embedding_dim if self._fallback_extractor else self._dim

    def _resolve_model_path(self, model_path: Optional[str]) -> Optional[str]:
        if model_path and os.path.isfile(model_path):
            return model_path

        candidates = [
            model_path,
            "models/osnet_x0_25.onnx",
            "models/mobilenetv3_reid.onnx",
            "models/reid.onnx",
            os.path.join(os.path.dirname(__file__), "..", "..", "models", "osnet_x0_25.onnx"),
            os.path.join(os.path.dirname(__file__), "..", "..", "models", "reid.onnx"),
            os.path.join(os.path.dirname(__file__), "..", "models", "osnet_x0_25.onnx"),
            os.path.join(os.path.dirname(__file__), "..", "models", "reid.onnx"),
        ]
        for c in candidates:
            if c and os.path.isfile(c):
                return os.path.abspath(c)
        return None

    def _init_session(self, model_path: str):
        providers_to_use = resolve_execution_providers()
        try:
            self.session = get_shared_onnx_session(
                model_path,
                providers=providers_to_use,
                intra_op_num_threads=self._intra_op_num_threads,
                inter_op_num_threads=self._inter_op_num_threads,
            )
            self.execution_provider = self.session.get_providers()[0]
            inp_node = self.session.get_inputs()[0]
            out_node = self.session.get_outputs()[0]
            self.input_name = inp_node.name
            self.output_name = out_node.name

            inp_shape = inp_node.shape
            self.expected_batch_size = 1
            self._is_dynamic_batch = False
            if len(inp_shape) == 4:
                if isinstance(inp_shape[0], int) and inp_shape[0] > 0:
                    self.expected_batch_size = inp_shape[0]
                else:
                    self._is_dynamic_batch = True
                    self.expected_batch_size = 16
                if isinstance(inp_shape[2], int) and isinstance(inp_shape[3], int):
                    self.input_height = inp_shape[2]
                    self.input_width = inp_shape[3]

            out_shape = out_node.shape
            if len(out_shape) >= 2 and isinstance(out_shape[-1], int):
                self._dim = out_shape[-1]

            print(
                f"[INFO] OnnxReIDExtractor loaded '{model_path}' (batch={self.expected_batch_size}, "
                f"input={self.input_width}x{self.input_height}, dim={self._dim}) on {self.execution_provider}"
            )
        except Exception as e:
            print(f"[WARN] Failed to initialize ONNX Re-ID session: {e}")
            self.session = None

    def _preprocess_to_chw(self, crop: np.ndarray) -> np.ndarray:
        """Resize and ImageNet-normalize one BGR crop into contiguous CHW float32."""
        resized = cv2.resize(crop, (self.input_width, self.input_height), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) * (1.0 / 255.0)
        return np.transpose((rgb - _IMAGENET_MEAN) / _IMAGENET_STD, (2, 0, 1))

    def _preprocess_crop(self, crop: np.ndarray) -> np.ndarray:
        """Resize, ImageNet-normalize, and pack BGR crop into NCHW batch tensor."""
        chw = self._preprocess_to_chw(crop)
        bs = max(1, int(getattr(self, "expected_batch_size", 1)))
        if bs > 1:
            batch = np.zeros((bs, 3, self.input_height, self.input_width), dtype=np.float32)
            batch[0] = chw
            return batch
        return np.ascontiguousarray(np.expand_dims(chw, axis=0), dtype=np.float32)

    def extract_crops(self, crops: Sequence[np.ndarray]) -> list[np.ndarray]:
        """Batch-extract L2-normalized embeddings, packing up to expected_batch_size per call."""
        if not crops:
            return []
        if self.session is None:
            return [self.extract_crop(c) for c in crops]
        out: list[np.ndarray] = [np.zeros(self._dim, dtype=np.float32) for _ in crops]
        valid = [
            (idx, c) for idx, c in enumerate(crops)
            if c is not None and c.size > 0 and c.shape[0] >= 2 and c.shape[1] >= 2
        ]
        bs = max(1, int(getattr(self, "expected_batch_size", 1)))
        is_dynamic = bool(getattr(self, "_is_dynamic_batch", False))
        for start in range(0, len(valid), bs):
            chunk = valid[start:start + bs]
            batch_len = len(chunk) if is_dynamic else (bs if bs > 1 else len(chunk))
            batch = np.zeros((batch_len, 3, self.input_height, self.input_width), dtype=np.float32)
            for slot, (_, crop) in enumerate(chunk):
                batch[slot] = self._preprocess_to_chw(crop)
            outputs = self.session.run([self.output_name], {self.input_name: batch})
            mat = np.asarray(outputs[0], dtype=np.float32)
            if mat.ndim == 1:
                mat = mat.reshape(1, -1)
            for slot, (orig_idx, _) in enumerate(chunk):
                vec = mat[slot].ravel()
                norm = np.linalg.norm(vec)
                out[orig_idx] = (vec / norm) if norm > 1e-7 else vec
        return out

    def extract_crop(self, crop: np.ndarray) -> np.ndarray:
        if self.session is None:
            if self._fallback_extractor is not None:
                return self._fallback_extractor.extract_crop(crop)
            return np.zeros(self._dim, dtype=np.float32)

        if crop is None or crop.size == 0 or crop.shape[0] < 2 or crop.shape[1] < 2:
            return np.zeros(self._dim, dtype=np.float32)

        return self.extract_crops([crop])[0]


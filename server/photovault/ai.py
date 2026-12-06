"""AI 推理引擎（纯本地 CPU 推理）。

- 语义搜索：Chinese-CLIP（ViT-B/16）图像/文本双塔编码器（ONNX，量化版），
  中文 query 原生支持（"食物"、"狗"），图像向量与文本向量在同一 512 维空间。
- 人脸：OpenCV 官方 YuNet 检测器 + SFace 特征模型（ONNX），
  128 维特征 + 余弦相似度（阈值 0.363，官方推荐值）。

模型文件缺失时所有功能优雅降级（available() = False），不阻塞服务启动。
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

from .config import APP_ROOT, settings

log = logging.getLogger("photovault.ai")

MODELS_DIR = APP_ROOT / "models" / "ai"
# Chinese-CLIP 合并导出：单文件双塔，同时输出 image_embeds / text_embeds（各 512 维）
CLIP_MODEL = MODELS_DIR / "ccip_text.onnx"
TOKENIZER_FILE = MODELS_DIR / "ccip_tokenizer.json"
YUNET_MODEL = MODELS_DIR / "face_detection_yunet.onnx"
SFACE_MODEL = MODELS_DIR / "face_recognition_sface.onnx"

# Chinese-CLIP 图像预处理（与 HF ChineseCLIPFeatureExtractor 一致）
CLIP_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
CLIP_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
CLIP_SIZE = 224
TEXT_MAX_LEN = 52          # Chinese-CLIP 文本长度上限
FACE_COS_THRESHOLD = 0.363 # SFace 官方余弦阈值
CLUSTER_THRESHOLD = 0.30   # 人脸聚类归并阈值（SFace 官方同一人判定点 sim≈0.313 附近；可在重聚类时调整）

# 人脸质量过滤（用 YuNet 关键点判姿态，侧脸/歪头/背影误检/过小脸不入库）
FACE_MIN_SIZE = 24          # 1024px 缩略图上脸宽下限（px）：老照片原图小，取低值保住可用脸；
                            # 低于此值（合照里的 9~12px 杂脸）特征基本是噪声
FACE_TILT_MAX = 0.30        # 两眼垂直差/眼距上限（严重歪头过滤）
FACE_NOSE_MAX = 0.30        # 鼻尖水平偏移/眼距上限（侧脸过滤）
FACE_EYE_RATIO_MIN = 0.28   # 眼距/脸宽下限（侧脸透视压缩/后脑勺误检过滤）


def set_cluster_threshold(v: float) -> None:
    """调整聚类归并阈值（影响后续增量聚类与重聚类默认值）。"""
    global CLUSTER_THRESHOLD
    CLUSTER_THRESHOLD = max(0.25, min(0.60, float(v)))

_lock = threading.Lock()


def available() -> bool:
    return CLIP_MODEL.exists() and TOKENIZER_FILE.exists()


def faces_available() -> bool:
    return YUNET_MODEL.exists() and SFACE_MODEL.exists()


class AIEngine:
    """懒加载单例：首次调用才把模型读进内存。"""

    def __init__(self) -> None:
        self._clip = None
        self._tokenizer = None
        self._yunet = None
        self._sface = None

    # ---- CLIP ----

    def _ensure_clip(self) -> None:
        if self._clip is not None:
            return
        import onnxruntime as ort
        opt = ort.SessionOptions()
        opt.log_severity_level = 4
        self._clip = ort.InferenceSession(str(CLIP_MODEL), opt, providers=["CPUExecutionProvider"])
        from tokenizers import Tokenizer
        self._tokenizer = Tokenizer.from_file(str(TOKENIZER_FILE))
        tok = self._tokenizer
        tok.enable_truncation(max_length=TEXT_MAX_LEN)
        pad_id = tok.token_to_id("[PAD]")
        if pad_id is None:
            pad_id = 0
        self._pad_id = pad_id
        log.info("AI: Chinese-CLIP 已加载（合并双塔模型）")

    def _preprocess_image(self, im) -> np.ndarray:
        """PIL Image → [3,224,224] float32（resize 短边 + 中心裁剪 + 归一化）。"""
        from PIL import Image as _Image
        w, h = im.size
        scale = CLIP_SIZE / min(w, h)
        nw, nh = max(CLIP_SIZE, round(w * scale)), max(CLIP_SIZE, round(h * scale))
        im = im.resize((nw, nh), _Image.Resampling.BICUBIC)
        left, top = (nw - CLIP_SIZE) // 2, (nh - CLIP_SIZE) // 2
        arr = np.asarray(im.crop((left, top, left + CLIP_SIZE, top + CLIP_SIZE)),
                         dtype=np.float32) / 255.0
        arr = (arr - CLIP_MEAN) / CLIP_STD
        return arr.transpose(2, 0, 1)  # HWC → CHW

    def _dummy_text(self, batch: int = 1) -> dict:
        ids = np.full((batch, TEXT_MAX_LEN), self._pad_id, dtype=np.int64)
        return {"input_ids": ids, "attention_mask": np.zeros((batch, TEXT_MAX_LEN), dtype=np.int64)}

    def _dummy_image(self, batch: int = 1) -> dict:
        return {"pixel_values": np.zeros((batch, 3, CLIP_SIZE, CLIP_SIZE), dtype=np.float32)}

    def embed_images(self, pil_images: list) -> np.ndarray:
        """批量图像 → [n,512] L2 归一化向量。"""
        self._ensure_clip()
        batch = np.stack([self._preprocess_image(im) for im in pil_images]).astype(np.float32)
        feed = {**self._dummy_text(), "pixel_values": batch}
        out_names = [o.name for o in self._clip.get_outputs()]
        out = self._clip.run(None, feed)[out_names.index("image_embeds")]
        return _l2(out.astype(np.float32))

    def embed_texts(self, texts: list[str]) -> np.ndarray:
        """批量中文/英文文本 → [n,512] L2 归一化向量。"""
        self._ensure_clip()
        ids_list, mask_list = [], []
        for t in texts:
            enc = self._tokenizer.encode(t)
            ids = list(enc.ids)
            mask = [1] * len(ids)
            while len(ids) < TEXT_MAX_LEN:
                ids.append(self._pad_id)
                mask.append(0)
            ids_list.append(ids[:TEXT_MAX_LEN])
            mask_list.append(mask[:TEXT_MAX_LEN])
        feed = {
            "input_ids": np.array(ids_list, dtype=np.int64),
            "attention_mask": np.array(mask_list, dtype=np.int64),
            **self._dummy_image(),
        }
        out_names = [o.name for o in self._clip.get_outputs()]
        out = self._clip.run(None, feed)[out_names.index("text_embeds")]
        return _l2(out.astype(np.float32))

    # ---- 人脸 ----

    def _ensure_faces(self) -> None:
        if self._yunet is not None:
            return
        self._yunet = __import__("cv2").FaceDetectorYN.create(
            str(YUNET_MODEL), "", (320, 320), score_threshold=0.6)
        self._sface = __import__("cv2").FaceRecognizerSF.create(str(SFACE_MODEL), "")
        log.info("AI: YuNet + SFace 已加载")

    def detect_and_embed_faces(self, bgr: np.ndarray) -> list[dict]:
        """BGR 图 → [{'bbox': (x,y,w,h), 'feature': np.float32[128]}]

        内置正脸过滤：脸太小、严重歪头、侧脸（鼻尖偏移/眼距压缩）、
        后脑勺误检的都不返回，避免污染聚类。
        """
        self._ensure_faces()
        import cv2
        h, w = bgr.shape[:2]
        self._yunet.setInputSize((w, h))
        ret, faces = self._yunet.detect(bgr)
        results = []
        if faces is not None:
            for face in faces:
                x, y, fw, fh = [int(v) for v in face[:4]]
                if fw < FACE_MIN_SIZE:
                    continue
                lm = face[4:14].reshape(5, 2)   # 右眼 左眼 鼻尖 右嘴角 左嘴角
                le, re_, nose = lm[1], lm[0], lm[2]
                eye_dist = float(np.hypot(*(le - re_)))
                if eye_dist < 1e-3:
                    continue
                # 严重歪头：两眼高度差占比过大
                if abs(le[1] - re_[1]) / eye_dist > FACE_TILT_MAX:
                    continue
                # 侧脸：鼻尖明显偏离两眼中点
                mid = (le + re_) / 2
                if abs(nose[0] - mid[0]) / eye_dist > FACE_NOSE_MAX:
                    continue
                # 侧脸透视压缩/后脑勺误检：眼距占脸宽比例过小
                if eye_dist / fw < FACE_EYE_RATIO_MIN:
                    continue
                aligned = self._sface.alignCrop(bgr, face)
                feat = self._sface.feature(aligned).flatten().astype(np.float32)
                results.append({"bbox": (x, y, fw, fh), "feature": feat})
        return results


def _l2(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return mat / norms


engine = AIEngine()


def models_dir_status() -> dict:
    return {
        "clip": CLIP_MODEL.exists(),
        "tokenizer": TOKENIZER_FILE.exists(),
        "yunet": YUNET_MODEL.exists(),
        "sface": SFACE_MODEL.exists(),
    }

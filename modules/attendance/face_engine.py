"""Server-side 1:1 face matching using OpenCV Zoo YuNet and SFace.

Incoming camera frames are decoded in memory and are never written to disk.
The persistent biometric reference is an AES-GCM encrypted SFace embedding.
"""

import base64
import json
import os
import threading
from functools import lru_cache

import cv2
import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from flask import current_app


class FaceInputError(ValueError):
    pass


class BiometricConfigurationError(RuntimeError):
    pass


def encryption_key():
    value = current_app.config.get("BIOMETRIC_ENCRYPTION_KEY") or os.getenv("BIOMETRIC_ENCRYPTION_KEY")
    if not value:
        raise BiometricConfigurationError(
            "BIOMETRIC_ENCRYPTION_KEY is missing. Configure it as a GitHub Codespaces secret "
            "or in the local .env file, then restart CONNECT."
        )
    try:
        key = base64.urlsafe_b64decode(value.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise BiometricConfigurationError("BIOMETRIC_ENCRYPTION_KEY must be URL-safe base64.") from exc
    if len(key) != 32:
        raise BiometricConfigurationError("BIOMETRIC_ENCRYPTION_KEY must decode to exactly 32 bytes.")
    return key


def _model_paths():
    root = current_app.root_path
    detector = current_app.config.get("FACE_DETECTOR_MODEL") or os.path.join(root, "modules", "attendance", "face_models", "face_detection_yunet_2023mar.onnx")
    recognizer = current_app.config.get("FACE_RECOGNIZER_MODEL") or os.path.join(root, "modules", "attendance", "face_models", "face_recognition_sface_2021dec.onnx")
    if not os.path.isfile(detector) or not os.path.isfile(recognizer):
        raise BiometricConfigurationError("YuNet/SFace model files are missing.")
    return detector, recognizer


# Thread-safe model instance caching
_model_instances = {"detector": None, "recognizer": None}
_model_init_lock = threading.Lock()
_model_initialized = False
# Lock for concurrent inference on shared model instances
_inference_lock = threading.Lock()


def _initialize_models_once():
    """Thread-safe lazy initialization of YuNet detector and SFace recognizer."""
    global _model_initialized
    if _model_initialized:
        return
    
    with _model_init_lock:
        if _model_initialized:
            return
        
        detector_path, recognizer_path = _model_paths()
        try:
            detector = cv2.FaceDetectorYN.create(detector_path, "", (320, 320), 0.85, 0.3, 5000)
            recognizer = cv2.FaceRecognizerSF.create(recognizer_path, "")
        except (cv2.error, AttributeError, RuntimeError) as exc:
            raise BiometricConfigurationError("OpenCV could not initialize the YuNet/SFace models.") from exc
        
        _model_instances["detector"] = detector
        _model_instances["recognizer"] = recognizer
        _model_initialized = True


def check_face_service():
    """Validate encryption configuration and initialize the detector and recognizer."""
    encryption_key()
    _initialize_models_once()


def extract_embedding(image_bytes):
    if not image_bytes or len(image_bytes) > current_app.config.get("BIOMETRIC_MAX_IMAGE_BYTES", 4 * 1024 * 1024):
        raise FaceInputError("Camera image is empty or larger than 4 MB.")
    try:
        image = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    except cv2.error as exc:
        raise FaceInputError("Camera data is not a supported image.") from exc
    if image is None:
        raise FaceInputError("Camera data is not a supported image.")
    height, width = image.shape[:2]
    if width < 160 or height < 160 or width * height > 16_000_000:
        raise FaceInputError("Camera image dimensions are outside the supported range.")
    
    _initialize_models_once()
    detector = _model_instances["detector"]
    recognizer = _model_instances["recognizer"]
    
    if detector is None or recognizer is None:
        raise BiometricConfigurationError("Face models not initialized.")
    
    # Protect YuNet detector and SFace recognizer from concurrent access
    with _inference_lock:
        try:
            detector.setInputSize((width, height))
            _, faces = detector.detect(image)
        except cv2.error as exc:
            raise BiometricConfigurationError("YuNet could not process the supplied image.") from exc
        if faces is None or len(faces) != 1:
            raise FaceInputError("Show exactly one clear face to the camera and try again.")
        try:
            aligned = recognizer.alignCrop(image, faces[0])
            embedding = recognizer.feature(aligned).astype(np.float32).reshape(-1)
        except cv2.error as exc:
            raise BiometricConfigurationError("SFace could not process the supplied image.") from exc
    if embedding.size == 0 or not np.isfinite(embedding).all():
        raise FaceInputError("The face could not be processed. Try again in better lighting.")
    return embedding.tolist()


def encrypt_embedding(embedding):
    key = encryption_key()
    nonce = os.urandom(12)
    clear = json.dumps(embedding, separators=(",", ":")).encode("utf-8")
    encrypted = AESGCM(key).encrypt(nonce, clear, b"CONNECT-face-template-v1")
    return "v1." + base64.urlsafe_b64encode(nonce + encrypted).decode("ascii")


def decrypt_embedding(value):
    if not value.startswith("v1."):
        raise BiometricConfigurationError("Face template format is not supported.")
    blob = base64.urlsafe_b64decode(value[3:].encode("ascii"))
    if len(blob) < 29:
        raise BiometricConfigurationError("Face template is corrupt.")
    clear = AESGCM(encryption_key()).decrypt(blob[:12], blob[12:], b"CONNECT-face-template-v1")
    result = json.loads(clear.decode("utf-8"))
    if not isinstance(result, list) or not result:
        raise BiometricConfigurationError("Face template is invalid.")
    return np.asarray(result, dtype=np.float32).reshape(1, -1)


def compare_embeddings(reference, probe):
    _initialize_models_once()
    recognizer = _model_instances["recognizer"]
    
    if recognizer is None:
        raise BiometricConfigurationError("Face recognizer not initialized.")
    
    probe_vector = np.asarray(probe, dtype=np.float32).reshape(1, -1)
    if reference.shape != probe_vector.shape:
        raise BiometricConfigurationError("Face templates use incompatible model dimensions.")
    
    # Protect SFace recognizer from concurrent access
    with _inference_lock:
        score = float(recognizer.match(reference, probe_vector, cv2.FaceRecognizerSF_FR_COSINE))
    threshold = float(current_app.config.get("FACE_MATCH_MIN_COSINE", 0.363))
    return score, score >= threshold
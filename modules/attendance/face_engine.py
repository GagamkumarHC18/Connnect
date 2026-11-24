"""Server-side 1:1 face matching using OpenCV Zoo YuNet and SFace.

Incoming camera frames are decoded in memory and are never written to disk.
The persistent biometric reference is an AES-GCM encrypted SFace embedding.
"""

import base64
import json
import os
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


@lru_cache(maxsize=8)
def _initialize_models(detector_path, recognizer_path, detector_mtime, detector_size, recognizer_mtime, recognizer_size):
    """Load both ONNX models once per model-file version to verify the service can run."""
    del detector_mtime, detector_size, recognizer_mtime, recognizer_size
    try:
        cv2.FaceDetectorYN.create(detector_path, "", (320, 320), 0.85, 0.3, 5000)
        cv2.FaceRecognizerSF.create(recognizer_path, "")
    except (cv2.error, AttributeError, RuntimeError) as exc:
        raise BiometricConfigurationError("OpenCV could not initialize the YuNet/SFace models.") from exc
    return True


def check_face_service():
    """Validate encryption configuration and initialize the detector and recognizer."""
    encryption_key()
    detector, recognizer = _model_paths()
    try:
        detector_stat = os.stat(detector)
        recognizer_stat = os.stat(recognizer)
    except OSError as exc:
        raise BiometricConfigurationError("YuNet/SFace model files cannot be read by the server.") from exc
    _initialize_models(
        detector, recognizer,
        detector_stat.st_mtime_ns, detector_stat.st_size,
        recognizer_stat.st_mtime_ns, recognizer_stat.st_size,
    )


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
    detector_model, recognizer_model = _model_paths()
    try:
        detector = cv2.FaceDetectorYN.create(detector_model, "", (320, 320), 0.85, 0.3, 5000)
        detector.setInputSize((width, height))
        _, faces = detector.detect(image)
    except cv2.error as exc:
        raise BiometricConfigurationError("YuNet could not load or process the supplied image.") from exc
    if faces is None or len(faces) != 1:
        raise FaceInputError("Show exactly one clear face to the camera and try again.")
    try:
        recognizer = cv2.FaceRecognizerSF.create(recognizer_model, "")
        aligned = recognizer.alignCrop(image, faces[0])
        embedding = recognizer.feature(aligned).astype(np.float32).reshape(-1)
    except cv2.error as exc:
        raise BiometricConfigurationError("SFace could not load or process the supplied image.") from exc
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
    detector_model, recognizer_model = _model_paths()
    del detector_model
    recognizer = cv2.FaceRecognizerSF.create(recognizer_model, "")
    probe_vector = np.asarray(probe, dtype=np.float32).reshape(1, -1)
    if reference.shape != probe_vector.shape:
        raise BiometricConfigurationError("Face templates use incompatible model dimensions.")
    score = float(recognizer.match(reference, probe_vector, cv2.FaceRecognizerSF_FR_COSINE))
    threshold = float(current_app.config.get("FACE_MATCH_MIN_COSINE", 0.363))
    return score, score >= threshold

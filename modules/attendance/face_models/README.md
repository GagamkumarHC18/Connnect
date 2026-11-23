# Face verification model files

These official OpenCV Zoo model files are used locally by the CONNECT server:

- YuNet face detector: `face_detection_yunet_2023mar.onnx`
- SFace face recognizer: `face_recognition_sface_2021dec.onnx`

They are loaded from this folder and are not served to browsers. The SFace model directory in OpenCV Zoo is licensed under Apache 2.0; its model README and matching demo are available at https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface. YuNet is from https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet.

The implementation uses OpenCV's SFace cosine matcher and its published 0.363 example threshold. That threshold is a starting operating point, not a CONNECT validation result. No liveness or presentation-attack detection is implemented, so photographs, screens, or injected video may pass a face match. This feature is not suitable as a sole high-assurance timekeeping control until independently evaluated with the actual workforce and devices.

Generate a private AES-256 key and store it only in deployment environment configuration, never in source control. For example: `python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`. Keep the same key available for decryption, back it up securely, and plan an explicit re-enrollment/rotation procedure before changing it.

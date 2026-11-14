from ultralytics import YOLO
from src.config.settings import MODEL_NAME

class YOLODetector:
    def __init__(self):
        self.model = YOLO(MODEL_NAME)
    
    def track(self, frame):
        return self.model.track(frame, persist=True, stream=True, verbose=False)

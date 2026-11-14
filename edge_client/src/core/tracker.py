import cv2
from datetime import datetime
from src.config.settings import AREA_CAM6_A, AREA_CAM6_B, CONF_THRESHOLD
from src.utils.video_utils import get_center

class TrafficTracker:
    def __init__(self):
        self.tracked_data = {}
        self.yolo_id_mapping = {}
        self.objects_trackeds = []
        self.accepted_classes = ["car", "person", "dog", "truck", "bus", "motorcycle", "bicycle"]

    def process_box(self, box, frame, names):
        x1, y1, x2, y2 = map(int, box.xyxy[0])
        conf = float(box.conf[0])
        cls = int(box.cls[0])
        name = names[cls]
        obj_id = int(box.id[0])

        if conf < CONF_THRESHOLD:
            return

        if name not in self.accepted_classes:
            if name not in self.objects_trackeds:
                print(f"[ID:{obj_id}] {name} is not tracked (conf: {conf:.2f})")
                self.objects_trackeds.append(name)
            return

        center = get_center(x1, y1, x2, y2)
        
        is_inside_A = cv2.pointPolygonTest(AREA_CAM6_A, center, False)
        is_inside_B = cv2.pointPolygonTest(AREA_CAM6_B, center, False)

        if is_inside_A < 0 and is_inside_B < 0:
            return

        # Generar UID único
        if obj_id not in self.yolo_id_mapping:
            self.yolo_id_mapping[obj_id] = f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{obj_id}"
        
        uid = self.yolo_id_mapping[obj_id]
        
        if uid not in self.tracked_data:
            self.tracked_data[uid] = {'name': name, 'ZONE_A': None, 'ZONE_B': None}

        # Registrar entradas
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if is_inside_A >= 0 and self.tracked_data[uid]['ZONE_A'] is None:
            self.tracked_data[uid]['ZONE_A'] = now_str
            print(f"[{uid}] {name} Entró a Zona A a las {now_str}")
            
        if is_inside_B >= 0 and self.tracked_data[uid]['ZONE_B'] is None:
            self.tracked_data[uid]['ZONE_B'] = now_str
            print(f"[{uid}] {name} Entró a Zona B a las {now_str}")

    def get_current_minute_counts(self):
        current_minute = datetime.now().strftime("%Y-%m-%d %H:%M")
        counts = {}
        for uid, data in self.tracked_data.items():
            times = [t for t in [data['ZONE_A'], data['ZONE_B']] if t is not None]
            if times:
                first_time = min(times)
                if first_time.startswith(current_minute):
                    name = data['name']
                    counts[name] = counts.get(name, 0) + 1
        return counts

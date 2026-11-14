import os
import csv

def save_to_csv(tracked_data):
    # Definir ruta de la carpeta data en la raíz del proyecto
    # Subimos un nivel desde src/utils/ para llegar a la raíz
    root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    data_dir = os.path.join(root_dir, "data")
    
    if not os.path.exists(data_dir):
        os.makedirs(data_dir)
        print(f"Directorio creado: {data_dir}")
        
    file_path = os.path.join(data_dir, "tracked.csv")
    file_exists = os.path.isfile(file_path)
    
    with open(file_path, mode='a', newline='') as file:
        writer = csv.writer(file)
        if not file_exists:
            writer.writerow(['unique_id', 'category', 'zone', 'timestamp'])
        
        for uid, data in tracked_data.items():
            if data['ZONE_A']:
                writer.writerow([uid, data['name'], 'A', data['ZONE_A']])
            if data['ZONE_B']:
                writer.writerow([uid, data['name'], 'B', data['ZONE_B']])
    
    print(f"Datos guardados exitosamente en {file_path}")

from __future__ import annotations


def test_device_heartbeat_updates_status_and_telemetry(client, device_headers) -> None:
    payload = {
        "device_id": "dev-mac-webcam-001",
        "cpu_temp_c": 48.5,
        "cpu_percent": 31.2,
        "ram_percent": 54.0,
        "cameras_online": [1, 4, 6],
        "cameras_offline": [7],
    }
    resp = client.post("/api/v1/devices/heartbeat", headers=device_headers, json=payload)
    assert resp.status_code == 200
    assert resp.json()["device_uid"] == "dev-mac-webcam-001"

    spoof_resp = client.post(
        "/api/v1/devices/heartbeat",
        headers=device_headers,
        json={**payload, "device_id": "rpi5-cliente-001"},
    )
    assert spoof_resp.status_code == 403


def test_live_relay_full_cycle(client, device_headers, operator_headers, valid_jpeg_bytes) -> None:
    device_uid = "dev-mac-webcam-001"

    # Sin comando pendiente
    poll_empty = client.get(f"/api/v1/devices/{device_uid}/commands", headers=device_headers)
    assert poll_empty.status_code == 200
    assert poll_empty.json()["action"] is None

    # Operador inicia live relay
    start_resp = client.post(
        f"/api/v1/devices/{device_uid}/live/start",
        headers=operator_headers,
        json={"camera_channel": 4, "ttl_seconds": 60},
    )
    assert start_resp.status_code == 200
    assert start_resp.json()["action"] == "START_LIVE"
    assert start_resp.json()["camera_channel"] == 4

    # Edge hace polling y recibe START_LIVE una sola vez
    poll_cmd = client.get(f"/api/v1/devices/{device_uid}/commands", headers=device_headers)
    assert poll_cmd.status_code == 200
    assert poll_cmd.json()["action"] == "START_LIVE"
    assert poll_cmd.json()["camera_channel"] == 4

    poll_again = client.get(f"/api/v1/devices/{device_uid}/commands", headers=device_headers)
    assert poll_again.json()["action"] is None

    # Edge envía live-frame JPEG
    push_resp = client.post(
        f"/api/v1/devices/{device_uid}/live-frame",
        headers=device_headers,
        data={"camera_channel": "4"},
        files={"file": ("live.jpg", valid_jpeg_bytes, "image/jpeg")},
    )
    assert push_resp.status_code == 204

    # Operador lee último frame en vivo
    get_live = client.get(f"/api/v1/devices/{device_uid}/live-frame", headers=operator_headers)
    assert get_live.status_code == 200
    assert get_live.content == valid_jpeg_bytes

    # Operador detiene live relay
    stop_resp = client.post(f"/api/v1/devices/{device_uid}/live/stop", headers=operator_headers)
    assert stop_resp.status_code == 200
    assert stop_resp.json()["action"] == "STOP_LIVE"

    assert client.get(f"/api/v1/devices/{device_uid}/live-frame", headers=operator_headers).status_code == 404
    poll_stop = client.get(f"/api/v1/devices/{device_uid}/commands", headers=device_headers)
    assert poll_stop.json()["action"] == "STOP_LIVE"


def test_admin_client_device_and_camera_provisioning(client, operator_headers) -> None:
    cli_resp = client.post(
        "/api/v1/clients",
        headers=operator_headers,
        json={"code": "CLI-PROD-002", "name": "Residencia Sur #12"},
    )
    assert cli_resp.status_code == 201
    client_id = cli_resp.json()["id"]

    dev_resp = client.post(
        f"/api/v1/clients/{client_id}/devices",
        headers=operator_headers,
        json={"device_uid": "rpi5-sur-012", "hostname_lan": "192.168.10.50"},
    )
    assert dev_resp.status_code == 201
    raw_api_key = dev_resp.json()["api_key"]
    assert raw_api_key.startswith("rc_edge_")

    cam_resp = client.post(
        f"/api/v1/clients/{client_id}/cameras",
        headers=operator_headers,
        json={
            "edge_device_id": dev_resp.json()["id"],
            "channel_number": 2,
            "name": "Portón Cochera",
            "zone_label": "Cochera",
        },
    )
    assert cam_resp.status_code == 201
    assert cam_resp.json()["channel_number"] == 2

    devices_resp = client.get(
        f"/api/v1/clients/{client_id}/devices",
        headers=operator_headers,
    )
    assert devices_resp.status_code == 200
    assert any(d["device_uid"] == "rpi5-sur-012" for d in devices_resp.json())

    cameras_resp = client.get(
        f"/api/v1/clients/{client_id}/cameras",
        headers=operator_headers,
    )
    assert cameras_resp.status_code == 200
    cameras_data = cameras_resp.json()
    assert len(cameras_data) == 1
    assert cameras_data[0]["channel_number"] == 2
    assert cameras_data[0]["name"] == "Portón Cochera"

    # Verificar que el nuevo dispositivo autentica inmediatamente
    hb = client.post(
        "/api/v1/devices/heartbeat",
        headers={"X-Device-Id": "rpi5-sur-012", "X-Api-Key": raw_api_key},
        json={"device_id": "rpi5-sur-012", "cameras_online": [2], "cameras_offline": []},
    )
    assert hb.status_code == 200

    # Aislamiento y validaciones negativas en /cameras
    unauth_cams = client.get(f"/api/v1/clients/{client_id}/cameras")
    assert unauth_cams.status_code == 401

    missing_cams = client.get(
        "/api/v1/clients/00000000-0000-0000-0000-000000000000/cameras",
        headers=operator_headers,
    )
    assert missing_cams.status_code == 404

    cli2_resp = client.post(
        "/api/v1/clients",
        headers=operator_headers,
        json={"code": "CLI-PROD-003", "name": "Bodega Norte"},
    )
    assert cli2_resp.status_code == 201
    client2_id = cli2_resp.json()["id"]

    cross_tenant_cam = client.post(
        f"/api/v1/clients/{client2_id}/cameras",
        headers=operator_headers,
        json={
            "edge_device_id": dev_resp.json()["id"],
            "channel_number": 1,
            "name": "Cámara Ajena",
        },
    )
    assert cross_tenant_cam.status_code == 400

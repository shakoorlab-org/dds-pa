# DDS-PA testbed — simulation and physical field ingress

Primary lab is now `dds-qa/testbed/` (Docker Compose multi-OS).

See **[../testbed/README.md](../testbed/README.md)** for:

- ROS 2 / Zephyr / Linux / netem topology
- Scenario runners (`e2`, `e6`, `e8`, `e10`)
- Real-device mapping table

The physical BLE/LoRa-to-Jetson measurement protocol is now specified in
**[../testbed/PHYSICAL_FIELD_PROTOCOL.md](../testbed/PHYSICAL_FIELD_PROTOCOL.md)**.

## Device inventory

| Role | You have? | Model / notes |
|------|-----------|---------------|
| Jetson edge gateway | ☑ | Jetson Nano; Wi-Fi backbone; J-Link RTT ingress |
| nRF52840 radio gateway | ☑ | PhEnODE; concurrent BLE scan + LoRa receive |
| BLE sensor node | ☑ | Danforth nRF52840; BME680-only paper image |
| LoRa sensor node | ☑ | Danforth nRF52840; compact multi-sensor packet |
| 2× SBC (E2 Ethernet) | ☑ | Jetson + TS-7970; isolated-switch wiring still to verify |
| Rover + ROS 2 (E10) | ☐ | |
| Zephyr MCU (E8) | ☑ | nRF52840 nodes available; cycle-count campaign remains |
| Wi-Fi controllable (E6) | ◐ | Jetson Wi-Fi works; controlled attenuation remains |

`./testbed/scripts/run_all.sh` remains the simulated artifact path. Physical
captures are retained separately under `testbed/results/physical/`; pilot data
must not be presented as a completed 30-trial hardware campaign.

# Physical phone network (gate 5)

From the original harness (`docs/mobile.md`, "Physical phone network check"), carried over as it was.

Before any network-related conclusion on a physical phone, record which Wi-Fi network the phone uses and whether that
network has a manual HTTP proxy: `python3 qa.py device network <run> --platform android` prints the network, the
system proxy, the run's proxy method and whether Proxyman answers. Both platforms store the proxy **per Wi-Fi
network**, so a proxy configured months ago for a debugging tool comes back as soon as the phone joins that network
again. `settings get global http_proxy` does **not** show a per-network proxy. Ask the tester before changing or
restoring a proxy the run did not set.

| Symptom | Likely proxy state |
| --- | --- |
| App hangs on the splash screen or shows `unable to reach the server`; the network log shows `failed to connect to /<ip> (port <port>)` | proxy points to a host that no longer runs a proxy (for example the Mac's address on an earlier day) |
| Short requests work, long or large ones (large uploads, slow requests) fail on one phone only with `Connection timed out` or a generic error | proxy points to a live debugging proxy that cuts long connections |
| One platform fails and the other passes at the same time on the same network | the phones do not take the same network path; compare their proxies before comparing the apps |

Compare platforms only when both phones take the same network path: both direct, or both through Proxyman.

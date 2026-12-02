// EnergyIQ — ESP32 smart meter firmware (CAT B, all 4 modules)
//
// Module 1 - Edge Device Configuration
//   M1F1  WiFi configuration (SSID / password)   -> Serial Monitor commands, or the
//                                                   "EnergyIQ-Setup" hotspot page (real board)
//   M1F2  Settings saved in flash (NVS)          -> Preferences library, survives power off
//   M1F3  Auto reconnect to WiFi                 -> on power restart + retries when WiFi drops
//   M1F4  Factory reset                          -> hold the BOOT button (GPIO 0) for 5 s, or type "reset"
// Module 2 - Multi-Zone Energy Monitoring
//   M2F1  Multi-zone voltage measurement         -> 1 voltage sensor (ZMPT101B) per zone / line
//   M2F2  Multi-zone current measurement         -> 1 CT clamp (SCT-013) per zone / line
// Module 3 - Edge-Based Alert & Protection System
//   M3F1  Overcurrent detection per zone         -> checkZone(), works without WiFi
//   M3F2  Over / under voltage detection         -> checkZone(), works without WiFi
//   M3F3  Save notification preferences          -> "notify" command, saved in flash
//   M3F4  Cloud alert transmission via MQTT      -> sendAlert()
// Module 4 - Data Transmission & Cloud Storage
//   M4F1  Real-time data transmission via MQTT   -> sendReading()
//   M4F2  Timestamp logging                      -> internet time (NTP), taken when measured
//
// Same order as the report (flow chart + activity diagram):
//   measure -> power / kWh -> timestamp -> edge check -> send to the cloud
//
// Each zone is one device in the EnergyIQ app (its own serial + API key).
// The 3 zones are Line 1, 2 and 3 in the report's circuit diagram.
//   ESP32 --MQTT (TLS)--> broker --> Node.js / Express bridge --> Supabase --> app
// If no MQTT broker is set, it sends straight to Supabase with HTTPS instead.
// It never uses both at the same time, so energy is not counted twice.
//
// Two jobs run side by side: loop() measures and checks, netTask() talks to the
// cloud. A slow internet connection therefore never stops the safety checks.
//
// Needs the library "PubSubClient" (Nick O'Leary).
// WOKWI 1 = run in the Wokwi simulator: the sliders stand in for the sensors.
// WOKWI 0 = real ESP32 with real sensors (calibrate V_CAL / I_CAL below).
#define WOKWI 1

#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <PubSubClient.h>
#include <esp_sntp.h>
#include <sys/time.h>
#include <time.h>
#if !WOKWI
#include <WebServer.h>
#include <DNSServer.h>
#endif

// ── Cloud (same publishable key as the app — safe to ship, Row Level Security protects data) ──
const char* SUPABASE_URL = "https://pdhcblffmifxagfaduoj.supabase.co";
const char* SUPABASE_KEY = "sb_publishable_sOYLPyexKVTdihRxVGjI9Q_IB2EuENh";

// ── Pins (ADC1 only — ADC2 does not work while WiFi is on) ──
const int MAX_ZONES = 3;
const int VOLT_PINS[MAX_ZONES] = {34, 36, 39};      // 36 = "VP" and 39 = "VN" on the board
const int CURRENT_PINS[MAX_ZONES] = {35, 32, 33};
const int BUTTON_PIN = 0;   // BOOT button on the ESP32 board
const int LED_PIN = 2;      // blue LED = WiFi
const int ALARM_PIN = 4;    // red LED = a zone has a problem

// ── Timing ──
const unsigned long SAMPLE_MS = 1000;             // measure + check every second
const unsigned long SEND_INTERVAL_MS = 5000;      // save one reading every 5 seconds
const unsigned long WIFI_RETRY_MS = 20000;
const unsigned long RESET_HOLD_MS = 5000;
const unsigned long LIMITS_REFRESH_MS = 60000;    // get the app's limits again
const unsigned long ALERT_REPEAT_MS = 601000;     // same problem still there after 10 min = new alert
const unsigned long CLOUD_RETRY_MS = 3000;
const unsigned long CLOUD_WAIT_MS = 10000;        // wait this long for the cloud's answer

// ── Edge check ──
const int BAD_SAMPLES = 2;      // 2 bad seconds in a row = alarm (ignores very short jumps)
const int GOOD_SAMPLES = 3;     // 3 good seconds in a row = alarm over
const float V_MARGIN = 2.0f;    // must be this far inside the limit to count as good
const float A_MARGIN = 0.5f;

// ── Offline storage (in memory: lost if the power goes off) ──
const int READING_SLOTS = 300;  // about 8 minutes with 3 zones, 25 minutes with 1 zone
const int ALERT_SLOTS = 20;

// ── Real sensor calibration (WOKWI 0 only). Check with a multimeter / clamp meter and adjust. ──
const float V_CAL[MAX_ZONES] = {0.30f, 0.30f, 0.30f};   // ADC counts -> volts (one trim pot per ZMPT101B)
const float I_CAL = 3.3f / 4095.0f * 30.0f;   // SCT-013-030: 30 A gives 1 V -> counts -> amps
const float I_NOISE = 0.05f;                  // below this the clamp reads 0 A

// ── Trusted root certificates (public). They prove that we talk to the real server. ──
// ISRG Root X1 + X2 = Let's Encrypt, GTS Root R1 + R4 = Google (used by Supabase),
// DigiCert Global Root G2 + Global Root CA = DigiCert (used by the EMQX Cloud broker).
// A broker that uses another certificate company needs its root certificate added here.
const char ROOT_CA[] = R"CERT(
-----BEGIN CERTIFICATE-----
MIIFazCCA1OgAwIBAgIRAIIQz7DSQONZRGPgu2OCiwAwDQYJKoZIhvcNAQELBQAw
TzELMAkGA1UEBhMCVVMxKTAnBgNVBAoTIEludGVybmV0IFNlY3VyaXR5IFJlc2Vh
cmNoIEdyb3VwMRUwEwYDVQQDEwxJU1JHIFJvb3QgWDEwHhcNMTUwNjA0MTEwNDM4
WhcNMzUwNjA0MTEwNDM4WjBPMQswCQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJu
ZXQgU2VjdXJpdHkgUmVzZWFyY2ggR3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBY
MTCCAiIwDQYJKoZIhvcNAQEBBQADggIPADCCAgoCggIBAK3oJHP0FDfzm54rVygc
h77ct984kIxuPOZXoHj3dcKi/vVqbvYATyjb3miGbESTtrFj/RQSa78f0uoxmyF+
0TM8ukj13Xnfs7j/EvEhmkvBioZxaUpmZmyPfjxwv60pIgbz5MDmgK7iS4+3mX6U
A5/TR5d8mUgjU+g4rk8Kb4Mu0UlXjIB0ttov0DiNewNwIRt18jA8+o+u3dpjq+sW
T8KOEUt+zwvo/7V3LvSye0rgTBIlDHCNAymg4VMk7BPZ7hm/ELNKjD+Jo2FR3qyH
B5T0Y3HsLuJvW5iB4YlcNHlsdu87kGJ55tukmi8mxdAQ4Q7e2RCOFvu396j3x+UC
B5iPNgiV5+I3lg02dZ77DnKxHZu8A/lJBdiB3QW0KtZB6awBdpUKD9jf1b0SHzUv
KBds0pjBqAlkd25HN7rOrFleaJ1/ctaJxQZBKT5ZPt0m9STJEadao0xAH0ahmbWn
OlFuhjuefXKnEgV4We0+UXgVCwOPjdAvBbI+e0ocS3MFEvzG6uBQE3xDk3SzynTn
jh8BCNAw1FtxNrQHusEwMFxIt4I7mKZ9YIqioymCzLq9gwQbooMDQaHWBfEbwrbw
qHyGO0aoSCqI3Haadr8faqU9GY/rOPNk3sgrDQoo//fb4hVC1CLQJ13hef4Y53CI
rU7m2Ys6xt0nUW7/vGT1M0NPAgMBAAGjQjBAMA4GA1UdDwEB/wQEAwIBBjAPBgNV
HRMBAf8EBTADAQH/MB0GA1UdDgQWBBR5tFnme7bl5AFzgAiIyBpY9umbbjANBgkq
hkiG9w0BAQsFAAOCAgEAVR9YqbyyqFDQDLHYGmkgJykIrGF1XIpu+ILlaS/V9lZL
ubhzEFnTIZd+50xx+7LSYK05qAvqFyFWhfFQDlnrzuBZ6brJFe+GnY+EgPbk6ZGQ
3BebYhtF8GaV0nxvwuo77x/Py9auJ/GpsMiu/X1+mvoiBOv/2X/qkSsisRcOj/KK
NFtY2PwByVS5uCbMiogziUwthDyC3+6WVwW6LLv3xLfHTjuCvjHIInNzktHCgKQ5
ORAzI4JMPJ+GslWYHb4phowim57iaztXOoJwTdwJx4nLCgdNbOhdjsnvzqvHu7Ur
TkXWStAmzOVyyghqpZXjFaH3pO3JLF+l+/+sKAIuvtd7u+Nxe5AW0wdeRlN8NwdC
jNPElpzVmbUq4JUagEiuTDkHzsxHpFKVK7q4+63SM1N95R1NbdWhscdCb+ZAJzVc
oyi3B43njTOQ5yOf+1CceWxG1bQVs5ZufpsMljq4Ui0/1lvh+wjChP4kqKOJ2qxq
4RgqsahDYVvTH9w7jXbyLeiNdd8XM2w9U/t7y0Ff/9yi0GE44Za4rF2LN9d11TPA
mRGunUHBcnWEvgJBQl9nJEiU0Zsnvgc/ubhPgXRR4Xq37Z0j4r7g1SgEEzwxA57d
emyPxgcYxn/eR44/KJ4EBs+lVDR3veyJm+kXQ99b21/+jh5Xos1AnX5iItreGCc=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICGzCCAaGgAwIBAgIQQdKd0XLq7qeAwSxs6S+HUjAKBggqhkjOPQQDAzBPMQsw
CQYDVQQGEwJVUzEpMCcGA1UEChMgSW50ZXJuZXQgU2VjdXJpdHkgUmVzZWFyY2gg
R3JvdXAxFTATBgNVBAMTDElTUkcgUm9vdCBYMjAeFw0yMDA5MDQwMDAwMDBaFw00
MDA5MTcxNjAwMDBaME8xCzAJBgNVBAYTAlVTMSkwJwYDVQQKEyBJbnRlcm5ldCBT
ZWN1cml0eSBSZXNlYXJjaCBHcm91cDEVMBMGA1UEAxMMSVNSRyBSb290IFgyMHYw
EAYHKoZIzj0CAQYFK4EEACIDYgAEzZvVn4CDCuwJSvMWSj5cz3es3mcFDR0HttwW
+1qLFNvicWDEukWVEYmO6gbf9yoWHKS5xcUy4APgHoIYOIvXRdgKam7mAHf7AlF9
ItgKbppbd9/w+kHsOdx1ymgHDB/qo0IwQDAOBgNVHQ8BAf8EBAMCAQYwDwYDVR0T
AQH/BAUwAwEB/zAdBgNVHQ4EFgQUfEKWrt5LSDv6kviejM9ti6lyN5UwCgYIKoZI
zj0EAwMDaAAwZQIwe3lORlCEwkSHRhtFcP9Ymd70/aTSVaYgLXTWNLxBo1BfASdW
tL4ndQavEi51mI38AjEAi/V3bNTIZargCyzuFJ0nN6T5U6VR5CmD1/iQMVtCnwr1
/q4AaOeMSQ+2b1tbFfLn
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIFVzCCAz+gAwIBAgINAgPlk28xsBNJiGuiFzANBgkqhkiG9w0BAQwFADBHMQsw
CQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2VzIExMQzEU
MBIGA1UEAxMLR1RTIFJvb3QgUjEwHhcNMTYwNjIyMDAwMDAwWhcNMzYwNjIyMDAw
MDAwWjBHMQswCQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZp
Y2VzIExMQzEUMBIGA1UEAxMLR1RTIFJvb3QgUjEwggIiMA0GCSqGSIb3DQEBAQUA
A4ICDwAwggIKAoICAQC2EQKLHuOhd5s73L+UPreVp0A8of2C+X0yBoJx9vaMf/vo
27xqLpeXo4xL+Sv2sfnOhB2x+cWX3u+58qPpvBKJXqeqUqv4IyfLpLGcY9vXmX7w
Cl7raKb0xlpHDU0QM+NOsROjyBhsS+z8CZDfnWQpJSMHobTSPS5g4M/SCYe7zUjw
TcLCeoiKu7rPWRnWr4+wB7CeMfGCwcDfLqZtbBkOtdh+JhpFAz2weaSUKK0Pfybl
qAj+lug8aJRT7oM6iCsVlgmy4HqMLnXWnOunVmSPlk9orj2XwoSPwLxAwAtcvfaH
szVsrBhQf4TgTM2S0yDpM7xSma8ytSmzJSq0SPly4cpk9+aCEI3oncKKiPo4Zor8
Y/kB+Xj9e1x3+naH+uzfsQ55lVe0vSbv1gHR6xYKu44LtcXFilWr06zqkUspzBmk
MiVOKvFlRNACzqrOSbTqn3yDsEB750Orp2yjj32JgfpMpf/VjsPOS+C12LOORc92
wO1AK/1TD7Cn1TsNsYqiA94xrcx36m97PtbfkSIS5r762DL8EGMUUXLeXdYWk70p
aDPvOmbsB4om3xPXV2V4J95eSRQAogB/mqghtqmxlbCluQ0WEdrHbEg8QOB+DVrN
VjzRlwW5y0vtOUucxD/SVRNuJLDWcfr0wbrM7Rv1/oFB2ACYPTrIrnqYNxgFlQID
AQABo0IwQDAOBgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4E
FgQU5K8rJnEaK0gnhS9SZizv8IkTcT4wDQYJKoZIhvcNAQEMBQADggIBAJ+qQibb
C5u+/x6Wki4+omVKapi6Ist9wTrYggoGxval3sBOh2Z5ofmmWJyq+bXmYOfg6LEe
QkEzCzc9zolwFcq1JKjPa7XSQCGYzyI0zzvFIoTgxQ6KfF2I5DUkzps+GlQebtuy
h6f88/qBVRRiClmpIgUxPoLW7ttXNLwzldMXG+gnoot7TiYaelpkttGsN/H9oPM4
7HLwEXWdyzRSjeZ2axfG34arJ45JK3VmgRAhpuo+9K4l/3wV3s6MJT/KYnAK9y8J
ZgfIPxz88NtFMN9iiMG1D53Dn0reWVlHxYciNuaCp+0KueIHoI17eko8cdLiA6Ef
MgfdG+RCzgwARWGAtQsgWSl4vflVy2PFPEz0tv/bal8xa5meLMFrUKTX5hgUvYU/
Z6tGn6D/Qqc6f1zLXbBwHSs09dR2CQzreExZBfMzQsNhFRAbd03OIozUhfJFfbdT
6u9AWpQKXCBfTkBdYiJ23//OYb2MI3jSNwLgjt7RETeJ9r/tSQdirpLsQBqvFAnZ
0E6yove+7u7Y/9waLd64NnHi/Hm3lCXRSHNboTXns5lndcEZOitHTtNCjv0xyBZm
2tIMPNuzjsmhDYAPexZ3FL//2wmUspO8IFgV6dtxQ/PeEMMA3KgqlbbC1j+Qa3bb
bP6MvPJwNQzcmRk13NfIRmPVNnGuV/u3gm3c
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIICCTCCAY6gAwIBAgINAgPlwGjvYxqccpBQUjAKBggqhkjOPQQDAzBHMQswCQYD
VQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2VzIExMQzEUMBIG
A1UEAxMLR1RTIFJvb3QgUjQwHhcNMTYwNjIyMDAwMDAwWhcNMzYwNjIyMDAwMDAw
WjBHMQswCQYDVQQGEwJVUzEiMCAGA1UEChMZR29vZ2xlIFRydXN0IFNlcnZpY2Vz
IExMQzEUMBIGA1UEAxMLR1RTIFJvb3QgUjQwdjAQBgcqhkjOPQIBBgUrgQQAIgNi
AATzdHOnaItgrkO4NcWBMHtLSZ37wWHO5t5GvWvVYRg1rkDdc/eJkTBa6zzuhXyi
QHY7qca4R9gq55KRanPpsXI5nymfopjTX15YhmUPoYRlBtHci8nHc8iMai/lxKvR
HYqjQjBAMA4GA1UdDwEB/wQEAwIBhjAPBgNVHRMBAf8EBTADAQH/MB0GA1UdDgQW
BBSATNbrdP9JNqPV2Py1PsVq8JQdjDAKBggqhkjOPQQDAwNpADBmAjEA6ED/g94D
9J+uHXqnLrmvT/aDHQ4thQEd0dlq7A/Cr8deVl5c1RxYIigL9zC2L7F8AjEA8GE8
p/SgguMh1YQdc4acLa/KNJvxn7kjNuK8YAOdgLOaVsjh4rsUecrNIdSUtUlD
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIDjjCCAnagAwIBAgIQAzrx5qcRqaC7KGSxHQn65TANBgkqhkiG9w0BAQsFADBh
MQswCQYDVQQGEwJVUzEVMBMGA1UEChMMRGlnaUNlcnQgSW5jMRkwFwYDVQQLExB3
d3cuZGlnaWNlcnQuY29tMSAwHgYDVQQDExdEaWdpQ2VydCBHbG9iYWwgUm9vdCBH
MjAeFw0xMzA4MDExMjAwMDBaFw0zODAxMTUxMjAwMDBaMGExCzAJBgNVBAYTAlVT
MRUwEwYDVQQKEwxEaWdpQ2VydCBJbmMxGTAXBgNVBAsTEHd3dy5kaWdpY2VydC5j
b20xIDAeBgNVBAMTF0RpZ2lDZXJ0IEdsb2JhbCBSb290IEcyMIIBIjANBgkqhkiG
9w0BAQEFAAOCAQ8AMIIBCgKCAQEAuzfNNNx7a8myaJCtSnX/RrohCgiN9RlUyfuI
2/Ou8jqJkTx65qsGGmvPrC3oXgkkRLpimn7Wo6h+4FR1IAWsULecYxpsMNzaHxmx
1x7e/dfgy5SDN67sH0NO3Xss0r0upS/kqbitOtSZpLYl6ZtrAGCSYP9PIUkY92eQ
q2EGnI/yuum06ZIya7XzV+hdG82MHauVBJVJ8zUtluNJbd134/tJS7SsVQepj5Wz
tCO7TG1F8PapspUwtP1MVYwnSlcUfIKdzXOS0xZKBgyMUNGPHgm+F6HmIcr9g+UQ
vIOlCsRnKPZzFBQ9RnbDhxSJITRNrw9FDKZJobq7nMWxM4MphQIDAQABo0IwQDAP
BgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBhjAdBgNVHQ4EFgQUTiJUIBiV
5uNu5g/6+rkS7QYXjzkwDQYJKoZIhvcNAQELBQADggEBAGBnKJRvDkhj6zHd6mcY
1Yl9PMWLSn/pvtsrF9+wX3N3KjITOYFnQoQj8kVnNeyIv/iPsGEMNKSuIEyExtv4
NeF22d+mQrvHRAiGfzZ0JFrabA0UWTW98kndth/Jsw1HKj2ZL7tcu7XUIOGZX1NG
Fdtom/DzMNU+MeKNhJ7jitralj41E6Vf8PlwUHBHQRFXGU7Aj64GxJUTFy8bJZ91
8rGOmaFvE7FBcf6IKshPECBV1/MUReXgRPTqh5Uykw7+U0b6LJ3/iyK5S9kJRaTe
pLiaWN0bfVKfjllDiIGknibVb63dDcY3fe0Dkhvld1927jyNxF1WW6LZZm6zNTfl
MrY=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIDrzCCApegAwIBAgIQCDvgVpBCRrGhdWrJWZHHSjANBgkqhkiG9w0BAQUFADBh
MQswCQYDVQQGEwJVUzEVMBMGA1UEChMMRGlnaUNlcnQgSW5jMRkwFwYDVQQLExB3
d3cuZGlnaWNlcnQuY29tMSAwHgYDVQQDExdEaWdpQ2VydCBHbG9iYWwgUm9vdCBD
QTAeFw0wNjExMTAwMDAwMDBaFw0zMTExMTAwMDAwMDBaMGExCzAJBgNVBAYTAlVT
MRUwEwYDVQQKEwxEaWdpQ2VydCBJbmMxGTAXBgNVBAsTEHd3dy5kaWdpY2VydC5j
b20xIDAeBgNVBAMTF0RpZ2lDZXJ0IEdsb2JhbCBSb290IENBMIIBIjANBgkqhkiG
9w0BAQEFAAOCAQ8AMIIBCgKCAQEA4jvhEXLeqKTTo1eqUKKPC3eQyaKl7hLOllsB
CSDMAZOnTjC3U/dDxGkAV53ijSLdhwZAAIEJzs4bg7/fzTtxRuLWZscFs3YnFo97
nh6Vfe63SKMI2tavegw5BmV/Sl0fvBf4q77uKNd0f3p4mVmFaG5cIzJLv07A6Fpt
43C/dxC//AH2hdmoRBBYMql1GNXRor5H4idq9Joz+EkIYIvUX7Q6hL+hqkpMfT7P
T19sdl6gSzeRntwi5m3OFBqOasv+zbMUZBfHWymeMr/y7vrTC0LUq7dBMtoM1O/4
gdW7jVg/tRvoSSiicNoxBN33shbyTApOB6jtSj1etX+jkMOvJwIDAQABo2MwYTAO
BgNVHQ8BAf8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUA95QNVbR
TLtm8KPiGxvDl7I90VUwHwYDVR0jBBgwFoAUA95QNVbRTLtm8KPiGxvDl7I90VUw
DQYJKoZIhvcNAQEFBQADggEBAMucN6pIExIK+t1EnE9SsPTfrgT1eXkIoyQY/Esr
hMAtudXH/vTBH1jLuG2cenTnmCmrEbXjcKChzUyImZOMkXDiqw8cvpOp/2PV5Adg
06O/nVsJ8dWO41P0jmP6P6fbtGbfYmbW0W5BjfIttep3Sp+dWOIrWcBAI+0tKIJF
PnlUkiaY4IBIqDfv8NZ5YBberOgOzW6sRBc4L0na4UU+Krk2U886UAb3LujEV0ls
YSEY1QSteDwsOoBrp+uvFRTp2InBuThs4pFsiv9kuXclVzDAGySj4dzp30d8tbQk
CAUw7C29C79Fv1C5qfPrmAESrciIxpg0X40KPMbp1ZWVbd4=
-----END CERTIFICATE-----
)CERT";

// ── Types (declared up here: Arduino puts function prototypes above the code) ──
struct Config {                  // settings saved in flash
  String ssid, pass;
  String serial[MAX_ZONES], key[MAX_ZONES];
  String mqttHost, mqttUser, mqttPass;
  int mqttPort = 8883;
  bool notifyCloud = true;       // M3F3: send alerts to the cloud / app
  bool notifyLed = true;         // M3F3: red alarm LED
  String meterId;                // random name of this meter in MQTT
};
struct Reading { float voltage, current, power, pf; };
struct Limits { float vMin, vMax, aMax; };
enum AlertType { OVERLOAD, VOLTAGE_HIGH, VOLTAGE_LOW, ALERT_TYPES };
struct Stamp { int64_t upMs, epochMs; };   // time since power on, and real time (0 = not known yet)
struct Item {                    // one reading or alert waiting to be sent
  int zone;
  Stamp at;
  Reading r;                     // reading
  double kwh;
  AlertType type;                // alert
  float value, limit;
};
struct Queue { Item* items; int size, first, count; };
struct EdgeState {
  int bad, good;
  bool active;                   // the problem is there now
  bool queued;                   // its alert is already waiting or sent
  unsigned long queuedAt;
};

const char* ALERT_NAMES[ALERT_TYPES] = {"overload", "voltage_high", "voltage_low"};
const Limits DEFAULT_LIMITS = {210, 250, 20};

Config cfg;                      // what you edit (only used by loop())
Config run;                      // copy made at start, never changed (used by both jobs)
Preferences prefs;
SemaphoreHandle_t flashLock, dataLock;   // flash / queues + limits: one job at a time

Item readingItems[READING_SLOTS], alertItems[ALERT_SLOTS];
Queue readingQueue = {readingItems, READING_SLOTS, 0, 0};
Queue alertQueue = {alertItems, ALERT_SLOTS, 0, 0};
Limits limits[MAX_ZONES];

EdgeState edge[MAX_ZONES][ALERT_TYPES];
double pendingKwh[MAX_ZONES];    // energy not yet put in a stored reading
int64_t lastSampleAt[MAX_ZONES];

volatile bool timeReady = false; // internet time is known
int64_t firstTimeOffset = 0;     // real time - time since power on, set once

bool setupMode = false;          // no WiFi saved yet
bool wasConnected = false;
unsigned long lastWifiTry = 0, lastSample = 0, lastSend = 0;
int wifiTries = 0;
bool buttonWarned = false;
String lineBuf;

// Prints one whole line at once, so the two jobs do not mix their text.
void logf(const char* format, ...) {
  char text[320];
  va_list args;
  va_start(args, format);
  vsnprintf(text, sizeof text, format, args);
  va_end(args);
  Serial.println(text);
}

// ───────────────────────────── Flash (M1F2 + M3F3) ─────────────────────────────
String zoneKey(const char* name, int z) { return String(name) + z; }

void loadConfig() {
  xSemaphoreTake(flashLock, portMAX_DELAY);
  prefs.begin("energyiq", false);
  cfg.ssid = prefs.getString("ssid", "");
  cfg.pass = prefs.getString("pass", "");
  cfg.mqttHost = prefs.getString("mhost", "");
  cfg.mqttPort = prefs.getInt("mport", 8883);
  cfg.mqttUser = prefs.getString("muser", "");
  cfg.mqttPass = prefs.getString("mpass", "");
  cfg.notifyCloud = prefs.getBool("ncloud", true);
  cfg.notifyLed = prefs.getBool("nled", true);
  cfg.meterId = prefs.getString("mid", "");
  if (cfg.meterId.length() != 16) {
    char id[17];
    snprintf(id, sizeof id, "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
    cfg.meterId = id;
    prefs.putString("mid", cfg.meterId);
  }
  for (int z = 0; z < MAX_ZONES; z++) {
    cfg.serial[z] = prefs.getString(zoneKey("s", z).c_str(), "");
    cfg.key[z] = prefs.getString(zoneKey("k", z).c_str(), "");
    limits[z] = DEFAULT_LIMITS;
    Limits saved;
    if (prefs.getBytesLength(zoneKey("l", z).c_str()) == sizeof saved) {
      prefs.getBytes(zoneKey("l", z).c_str(), &saved, sizeof saved);
      if (validLimits(saved)) limits[z] = saved;
    }
  }
  prefs.end();
  xSemaphoreGive(flashLock);
}

void saveConfig() {
  xSemaphoreTake(flashLock, portMAX_DELAY);
  prefs.begin("energyiq", false);
  prefs.putString("ssid", cfg.ssid);
  prefs.putString("pass", cfg.pass);
  prefs.putString("mhost", cfg.mqttHost);
  prefs.putInt("mport", cfg.mqttPort);
  prefs.putString("muser", cfg.mqttUser);
  prefs.putString("mpass", cfg.mqttPass);
  prefs.putBool("ncloud", cfg.notifyCloud);
  prefs.putBool("nled", cfg.notifyLed);
  for (int z = 0; z < MAX_ZONES; z++) {
    prefs.putString(zoneKey("s", z).c_str(), cfg.serial[z]);
    prefs.putString(zoneKey("k", z).c_str(), cfg.key[z]);
  }
  prefs.end();
  xSemaphoreGive(flashLock);
}

void saveLimits(int z, const Limits& l) {
  xSemaphoreTake(flashLock, portMAX_DELAY);
  prefs.begin("energyiq", false);
  prefs.putBytes(zoneKey("l", z).c_str(), &l, sizeof l);
  prefs.end();
  xSemaphoreGive(flashLock);
}

// M1F4: wipe everything and start again in setup mode.
void factoryReset() {
  xSemaphoreTake(flashLock, portMAX_DELAY);   // never given back: nothing can be saved after the wipe
  logf("\n*** FACTORY RESET: all settings erased from flash. Restarting... ***");
  prefs.begin("energyiq", false);
  prefs.clear();
  prefs.end();
  delay(1000);
  ESP.restart();
}

// ───────────────────────────── Input checks ─────────────────────────────
bool validLimits(const Limits& l) {
  return l.vMin > 0 && l.vMin < l.vMax && l.vMax <= 1000 && l.aMax > 0 && l.aMax <= 1000;
}

// Any serial the app accepts (spaces too), except characters that would break the JSON we send.
bool validSerial(const String& s) {
  if (s.length() < 1 || s.length() > 50) return false;
  for (char c : s) if ((unsigned char)c < 32 || c == '"' || c == '\\') return false;
  return true;
}

bool validKey(const String& k) {   // API key is a UUID: 8-4-4-4-12 hex digits
  if (k.length() != 36) return false;
  for (int i = 0; i < 36; i++) {
    char c = k[i];
    if (i == 8 || i == 13 || i == 18 || i == 23) { if (c != '-') return false; }
    else if (!isxdigit((unsigned char)c)) return false;
  }
  return true;
}

bool validHost(const String& h) {
  if (h.length() < 3 || h.length() > 100) return false;
  for (char c : h) if (!isalnum((unsigned char)c) && c != '.' && c != '-') return false;
  return true;
}

int zoneCount() {
  int n = 0;
  for (int z = 0; z < MAX_ZONES; z++) if (cfg.serial[z].length()) n++;
  return n;
}

// ───────────────────────────── Serial setup (M1F1 + M3F3) ─────────────────────────────
void printHelp() {
  Serial.println("\nCommands (type and press Enter):");
  Serial.println("  ssid <wifi name>             set WiFi name");
  Serial.println("  pass <wifi password>         set WiFi password (just 'pass' = no password)");
  Serial.println("  zone <1-3> <serial> <apikey> link a zone to a device from the app");
  Serial.println("  zone <1-3> clear             remove a zone");
  Serial.println("  mqtt <host> <port>           set the MQTT broker (TLS port, usually 8883)");
  Serial.println("  mqttuser <name>              set the MQTT user name");
  Serial.println("  mqttpass <password>          set the MQTT password");
  Serial.println("  mqtt off                     no MQTT: send with HTTPS");
  Serial.println("  notify cloud on|off          send this meter's alerts to the app (works at once)");
  Serial.println("  notify led on|off            red alarm LED (works at once)");
  Serial.println("  show                         show saved settings");
  Serial.println("  restart                      restart and use the new settings");
  Serial.println("  reset                        factory reset (erase everything)");
  Serial.println("  help                         this list");
}

void printConfig() {
  Serial.println("\n--- Saved settings (flash) ---");
  Serial.printf("  WiFi name : %s\n", cfg.ssid.length() ? cfg.ssid.c_str() : "(not set)");
  Serial.printf("  WiFi pass : %s\n", cfg.pass.length() ? "********" : "(none)");
  if (cfg.mqttHost.length())
    Serial.printf("  Send with : MQTT  %s:%d  user %s  password %s\n", cfg.mqttHost.c_str(), cfg.mqttPort,
                  cfg.mqttUser.length() ? cfg.mqttUser.c_str() : "(not set)", cfg.mqttPass.length() ? "********" : "(not set)");
  else
    Serial.println("  Send with : HTTPS (no MQTT broker set)");
  Serial.printf("  Alerts    : cloud %s, red LED %s\n", cfg.notifyCloud ? "ON" : "OFF", cfg.notifyLed ? "ON" : "OFF");
  for (int z = 0; z < MAX_ZONES; z++) {
    if (cfg.serial[z].length()) {
      Limits l = getLimits(z);
      Serial.printf("  Zone %d    : %s  key %s...  (voltage GPIO %d, CT clamp GPIO %d)\n", z + 1,
                    cfg.serial[z].c_str(), cfg.key[z].substring(0, 8).c_str(), VOLT_PINS[z], CURRENT_PINS[z]);
      Serial.printf("              limits %.0f-%.0f V, max %.1f A\n", l.vMin, l.vMax, l.aMax);
    } else {
      Serial.printf("  Zone %d    : (empty)\n", z + 1);
    }
  }
  Serial.println("------------------------------");
}

void handleCommand(String line) {
  line.trim();
  if (!line.length()) return;
  int sp = line.indexOf(' ');
  String cmd = sp < 0 ? line : line.substring(0, sp);
  String arg = sp < 0 ? "" : line.substring(sp + 1);
  arg.trim();
  cmd.toLowerCase();

  if (cmd == "help") {
    printHelp();
  } else if (cmd == "show") {
    printConfig();
  } else if (cmd == "ssid") {
    if (!arg.length() || arg.length() > 32) { Serial.println("WiFi name must be 1-32 characters."); return; }
    cfg.ssid = arg; saveConfig();
    Serial.printf("OK - WiFi name saved: %s  (type 'restart' to connect)\n", arg.c_str());
  } else if (cmd == "pass") {
    if (arg.length() > 63) { Serial.println("Password is too long (max 63)."); return; }
    cfg.pass = arg; saveConfig();
    Serial.println(arg.length() ? "OK - WiFi password saved." : "OK - no WiFi password.");
  } else if (cmd == "mqtt") {
    if (arg == "off") {
      cfg.mqttHost = ""; saveConfig();
      Serial.println("OK - MQTT off, HTTPS will be used. Type 'restart'.");
      return;
    }
    int sp2 = arg.indexOf(' ');
    String host = sp2 < 0 ? arg : arg.substring(0, sp2);
    int port = sp2 < 0 ? 8883 : arg.substring(sp2 + 1).toInt();
    if (!validHost(host)) { Serial.println("Bad broker name. Type only the host, without mqtts://"); return; }
    if (port < 1 || port > 65535) { Serial.println("Port must be 1-65535 (usually 8883)."); return; }
    if (port == 1883) { Serial.println("Port 1883 is not encrypted. Use the TLS port (usually 8883)."); return; }
    cfg.mqttHost = host; cfg.mqttPort = port; saveConfig();
    Serial.printf("OK - MQTT broker saved: %s:%d. Set mqttuser and mqttpass, then type 'restart'.\n", host.c_str(), port);
  } else if (cmd == "mqttuser") {
    if (!arg.length() || arg.length() > 64) { Serial.println("MQTT user name must be 1-64 characters."); return; }
    cfg.mqttUser = arg; saveConfig();
    Serial.println("OK - MQTT user name saved. Type 'restart' when ready.");
  } else if (cmd == "mqttpass") {
    if (!arg.length() || arg.length() > 128) { Serial.println("MQTT password must be 1-128 characters."); return; }
    cfg.mqttPass = arg; saveConfig();
    Serial.println("OK - MQTT password saved. Type 'restart' when ready.");
  } else if (cmd == "notify") {   // M3F3
    arg.toLowerCase();
    if (arg == "cloud on") cfg.notifyCloud = true;
    else if (arg == "cloud off") cfg.notifyCloud = false;
    else if (arg == "led on") cfg.notifyLed = true;
    else if (arg == "led off") cfg.notifyLed = false;
    else { Serial.println("Format:  notify cloud on|off   or   notify led on|off"); return; }
    saveConfig();
    Serial.printf("OK - saved to flash: cloud alerts %s, red LED %s\n",
                  cfg.notifyCloud ? "ON" : "OFF", cfg.notifyLed ? "ON" : "OFF");
  } else if (cmd == "zone") {
    int sp2 = arg.indexOf(' ');
    int z = (sp2 < 0 ? arg : arg.substring(0, sp2)).toInt() - 1;
    if (z < 0 || z >= MAX_ZONES) { Serial.println("Zone must be 1, 2 or 3."); return; }
    String rest = sp2 < 0 ? "" : arg.substring(sp2 + 1);
    rest.trim();
    if (rest == "clear") {
      cfg.serial[z] = ""; cfg.key[z] = ""; saveConfig();
      Serial.printf("OK - zone %d removed. Type 'restart'.\n", z + 1);
      return;
    }
    // The API key is the LAST word; everything before it is the serial (so a serial may contain spaces).
    int sp3 = rest.lastIndexOf(' ');
    String serial = sp3 < 0 ? rest : rest.substring(0, sp3);
    String key = sp3 < 0 ? "" : rest.substring(sp3 + 1);
    serial.trim(); key.trim();
    key.toLowerCase();
    if (!validSerial(serial)) { Serial.println("Bad serial. Copy it again from the app (example ESP32-001)."); return; }
    if (!validKey(key)) {
      Serial.printf("Bad API key (got %u characters, need 36). Copy it again from the app.\n", (unsigned)key.length());
      Serial.println("Format:  zone 1 <serial> <apikey>");
      return;
    }
    for (int other = 0; other < MAX_ZONES; other++) {
      if (other != z && cfg.serial[other] == serial) {
        Serial.printf("Zone %d already uses this device. Each zone needs its own device.\n", other + 1);
        return;
      }
    }
    cfg.serial[z] = serial; cfg.key[z] = key; saveConfig();
    Serial.printf("OK - zone %d = '%s'  key %s...  saved to flash. Type 'restart' to use it.\n",
                  z + 1, serial.c_str(), key.substring(0, 8).c_str());
  } else if (cmd == "restart") {
    Serial.println("Restarting...");
    delay(500);
    ESP.restart();
  } else if (cmd == "reset") {
    factoryReset();
  } else {
    Serial.println("Unknown command. Type 'help'.");
  }
}

void readSerial() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\n' || c == '\r') { handleCommand(lineBuf); lineBuf = ""; }
    else if (lineBuf.length() < 200) lineBuf += c;
  }
}

// ───────────────────────────── Setup hotspot page (M1F1, real board only) ─────────────────────────────
#if !WOKWI
WebServer server(80);
DNSServer dns;

String htmlEscape(const String& s) {
  String o;
  for (char c : s) {
    if (c == '<') o += "&lt;"; else if (c == '>') o += "&gt;";
    else if (c == '"') o += "&quot;"; else if (c == '&') o += "&amp;";
    else if (c == '\'') o += "&#39;"; else o += c;
  }
  return o;
}

void handleRoot() {
  String h = F("<!doctype html><meta name=viewport content='width=device-width'>"
               "<title>EnergyIQ Setup</title><style>body{font-family:sans-serif;max-width:420px;margin:20px auto;padding:0 12px}"
               "input{width:100%;padding:8px;margin:4px 0 12px;box-sizing:border-box}input[type=checkbox]{width:auto}"
               "button{padding:10px 20px}</style>"
               "<h2>EnergyIQ meter setup</h2><form method=post action=/save>"
               "<b>WiFi</b><br>Name<input name=ssid required maxlength=32 value='");
  h += htmlEscape(cfg.ssid) + "'>Password<input name=pass type=password maxlength=63>";
  for (int z = 0; z < MAX_ZONES; z++) {
    h += "<b>Zone " + String(z + 1) + "</b> (voltage GPIO " + String(VOLT_PINS[z]) + ", CT clamp GPIO " + String(CURRENT_PINS[z]) + ")<br>";
    h += "Serial<input name=s" + String(z) + " maxlength=50 value='" + htmlEscape(cfg.serial[z]) + "'>";
    h += "API key<input name=k" + String(z) + " maxlength=36 value='" + htmlEscape(cfg.key[z]) + "'>";
  }
  h += "<b>MQTT broker</b> (empty = send with HTTPS)<br>Host<input name=mhost maxlength=100 value='" + htmlEscape(cfg.mqttHost) + "'>";
  h += "TLS port<input name=mport type=number min=1 max=65535 value='" + String(cfg.mqttPort) + "'>";
  h += "User name<input name=muser maxlength=64 value='" + htmlEscape(cfg.mqttUser) + "'>";
  h += "Password<input name=mpass type=password maxlength=128>";
  h += String("<b>Alerts</b><br><label><input type=checkbox name=ncloud") + (cfg.notifyCloud ? " checked" : "") + "> Send alerts to the app</label><br>";
  h += String("<label><input type=checkbox name=nled") + (cfg.notifyLed ? " checked" : "") + "> Red alarm LED</label><br>";
  h += F("<button>Save and restart</button></form>");
  server.send(200, "text/html", h);
}

void handleSave() {
  Config next = cfg;
  next.ssid = server.arg("ssid");
  next.pass = server.arg("pass");
  next.mqttHost = server.arg("mhost");
  next.mqttHost.trim();
  next.mqttPort = server.arg("mport").toInt();
  next.mqttUser = server.arg("muser");
  next.mqttPass = server.arg("mpass");
  next.notifyCloud = server.hasArg("ncloud");
  next.notifyLed = server.hasArg("nled");
  String error;
  if (!next.ssid.length() || next.ssid.length() > 32 || next.pass.length() > 63) error = "Check the WiFi name and password";
  for (int z = 0; z < MAX_ZONES; z++) {
    String s = server.arg("s" + String(z)), k = server.arg("k" + String(z));
    s.trim(); k.trim(); k.toLowerCase();
    if (s.length() && (!validSerial(s) || !validKey(k))) error = "Zone " + String(z + 1) + ": bad serial or API key";
    next.serial[z] = s; next.key[z] = s.length() ? k : "";
    for (int other = 0; other < z; other++)
      if (s.length() && next.serial[other] == s) error = "Each zone needs its own device";
  }
  if (!next.mqttHost.length()) next.mqttPort = 8883;
  else if (!validHost(next.mqttHost) || next.mqttPort < 1 || next.mqttPort > 65535 || next.mqttPort == 1883 ||
           !next.mqttUser.length() || next.mqttUser.length() > 64 || !next.mqttPass.length() || next.mqttPass.length() > 128)
    error = "MQTT needs a host, a TLS port (not 1883), a user name and a password";
  if (error.length()) { server.send(400, "text/plain", error); return; }
  cfg = next;
  saveConfig();
  server.send(200, "text/html", "<h3>Saved. The meter restarts and connects to your WiFi.</h3>");
  delay(1500);
  ESP.restart();
}

void startHotspot() {
  WiFi.mode(WIFI_AP);
  WiFi.softAP("EnergyIQ-Setup");
  dns.start(53, "*", WiFi.softAPIP());          // any website opens the setup page
  server.on("/", handleRoot);
  server.on("/save", HTTP_POST, handleSave);
  server.onNotFound(handleRoot);
  server.begin();
  Serial.printf("Setup hotspot 'EnergyIQ-Setup' is on. Connect your phone, then open http://%s\n",
                WiFi.softAPIP().toString().c_str());
}
#endif

// ───────────────────────────── WiFi (M1F3) ─────────────────────────────
void connectWifi() {
  wifiTries++;
  logf("Connecting to WiFi '%s' (try %d)...", run.ssid.c_str(), wifiTries);
  if (wifiTries > 1) {   // only stop an old try; never cancel the first one
    WiFi.disconnect();
    delay(200);
  }
#if WOKWI
  WiFi.begin(run.ssid.c_str(), run.pass.c_str(), 6);   // channel 6 = Wokwi-GUEST, skips the scan
#else
  WiFi.begin(run.ssid.c_str(), run.pass.c_str());
#endif
  lastWifiTry = millis();
}

void checkWifi() {
  bool up = WiFi.status() == WL_CONNECTED;
  if (up && !wasConnected) {
    logf("WiFi connected. IP %s", WiFi.localIP().toString().c_str());
    wifiTries = 0;
  } else if (!up && wasConnected) {
    logf("WiFi lost - reconnecting by itself. Measuring and checking continue.");
    lastWifiTry = millis() - WIFI_RETRY_MS;
  }
  wasConnected = up;
  if (!up && millis() - lastWifiTry >= WIFI_RETRY_MS) connectWifi();
}

// ───────────────────────────── Time (M4F2) ─────────────────────────────
int64_t upMs() { return esp_timer_get_time() / 1000; }

int64_t epochMs() {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

// Called once for each sample. Its reading and its alerts share this exact time.
Stamp stampNow() { return {upMs(), timeReady ? epochMs() : 0}; }

// A sample taken before the internet time was known gets its real time here. The
// result never changes, so sending a message again cannot save it twice.
int64_t realTime(const Stamp& s) { return s.epochMs ? s.epochMs : s.upMs + firstTimeOffset; }

// Example: 2026-12-01T10:30:05.123Z (UTC; the app shows local time)
String isoTime(int64_t ms) {
  time_t seconds = ms / 1000;
  struct tm t;
  gmtime_r(&seconds, &t);
  char text[48];
  snprintf(text, sizeof text, "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ", t.tm_year + 1900, t.tm_mon + 1,
           t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, (int)(ms % 1000));
  return text;
}

// ───────────────────────────── Measurement (M2F1 + M2F2) ─────────────────────────────
#if WOKWI
// Voltage sliders: middle = 230 V (range 180-280 V). Current sliders: 0-30 A.
float slider(int pin) { return analogRead(pin) / 4095.0f; }

Reading measureZone(int z) {
  float v = (180.0f + slider(VOLT_PINS[z]) * 100.0f) * (1 + random(-5, 6) / 1000.0f);
  float i = slider(CURRENT_PINS[z]) * 30.0f * (1 + random(-20, 21) / 1000.0f);
  float pf = i > 0 ? 0.90f + random(0, 81) / 1000.0f : 0;
  return {v, i, v * i * pf, pf};
}
#else
// Samples this zone's voltage sensor and CT clamp together for 200 ms
// (10 mains cycles at 50 Hz). Sensors sit on a DC mid-point, so the AC part is
// worked out from the variance; real power comes from the V x I covariance.
Reading measureZone(int z) {
  const int pinV = VOLT_PINS[z], pinI = CURRENT_PINS[z];
  double sv = 0, si = 0, svv = 0, sii = 0, svi = 0;
  long n = 0;
  unsigned long start = millis();
  while (millis() - start < 200) {
    double v = analogRead(pinV), i = analogRead(pinI);
    sv += v; si += i; svv += v * v; sii += i * i; svi += v * i; n++;
  }
  double mv = sv / n, mi = si / n;
  double vrms = sqrt(max(0.0, svv / n - mv * mv)) * V_CAL[z];
  double irms = sqrt(max(0.0, sii / n - mi * mi)) * I_CAL;
  double p = (svi / n - mv * mi) * V_CAL[z] * I_CAL;
  if (irms < I_NOISE) { irms = 0; p = 0; }
  double pf = (vrms > 0 && irms > 0) ? constrain(p / (vrms * irms), 0.0, 1.0) : 0;
  return {(float)vrms, (float)irms, (float)max(0.0, p), (float)pf};
}
#endif

// ───────────────────────────── Waiting messages ─────────────────────────────
// loop() adds at the end, netTask() removes from the front only after the cloud has answered.
bool pushItem(Queue& q, const Item& item) {
  xSemaphoreTake(dataLock, portMAX_DELAY);
  bool ok = q.count < q.size;
  if (ok) {
    q.items[(q.first + q.count) % q.size] = item;
    q.count++;
  }
  xSemaphoreGive(dataLock);
  return ok;
}

bool peekItem(Queue& q, Item& item) {
  xSemaphoreTake(dataLock, portMAX_DELAY);
  bool ok = q.count > 0;
  if (ok) item = q.items[q.first];
  xSemaphoreGive(dataLock);
  return ok;
}

void popItem(Queue& q) {
  xSemaphoreTake(dataLock, portMAX_DELAY);
  q.first = (q.first + 1) % q.size;
  q.count--;
  xSemaphoreGive(dataLock);
}

int itemCount(Queue& q) {
  xSemaphoreTake(dataLock, portMAX_DELAY);
  int n = q.count;
  xSemaphoreGive(dataLock);
  return n;
}

Limits getLimits(int z) {
  xSemaphoreTake(dataLock, portMAX_DELAY);
  Limits l = limits[z];
  xSemaphoreGive(dataLock);
  return l;
}

// ───────────────────────────── Edge check (M3F1 + M3F2) ─────────────────────────────
// bad = outside the limit, good = safely inside it. Between the two nothing changes,
// so a value close to the limit does not turn the alarm on and off all the time.
// Returns true when a new alert was added.
bool checkOne(int z, AlertType type, bool bad, bool good, float value, float limit, const Stamp& at) {
  EdgeState& e = edge[z][type];
  if (bad) {
    e.good = 0;
    if (e.bad < BAD_SAMPLES) e.bad++;
    if (!e.active && e.bad >= BAD_SAMPLES) {
      e.active = true;
      e.queued = false;
      logf("!!! EDGE ALERT zone %d %s: %.2f (limit %.1f)%s", z + 1, ALERT_NAMES[type], value, limit,
           cfg.notifyCloud ? "" : "  - not sent, cloud alerts are OFF");
    }
  } else {
    e.bad = 0;
    e.good = good ? e.good + 1 : 0;
    if (e.active && e.good >= GOOD_SAMPLES) {
      e.active = false;
      logf("    Zone %d %s is over: back to normal.", z + 1, ALERT_NAMES[type]);
    }
  }
  if (!e.active || !bad || !cfg.notifyCloud) return false;
  if (e.queued && millis() - e.queuedAt < ALERT_REPEAT_MS) return false;

  Item item = {};
  item.zone = z;
  item.at = at;
  item.type = type;
  item.value = value;
  item.limit = limit;
  if (!pushItem(alertQueue, item)) return false;   // full: tried again in the next second
  e.queued = true;
  e.queuedAt = millis();
  return true;
}

bool checkZone(int z, const Reading& r, const Stamp& at) {
  Limits l = getLimits(z);
  bool added = checkOne(z, OVERLOAD, r.current > l.aMax, r.current <= l.aMax - min(A_MARGIN, l.aMax * 0.1f), r.current, l.aMax, at);
  added |= checkOne(z, VOLTAGE_HIGH, r.voltage > l.vMax, r.voltage <= l.vMax - V_MARGIN, r.voltage, l.vMax, at);
  added |= checkOne(z, VOLTAGE_LOW, r.voltage < l.vMin, r.voltage >= l.vMin + V_MARGIN, r.voltage, l.vMin, at);
  return added;
}

// Same steps as the report: measure -> kWh -> timestamp -> edge check -> ready to send.
void measureAll() {
  bool sendNow = millis() - lastSend >= SEND_INTERVAL_MS;
  if (sendNow) lastSend = millis();
  for (int z = 0; z < MAX_ZONES; z++) {
    if (!run.serial[z].length()) continue;
    Reading r = measureZone(z);
    Stamp at = stampNow();
    if (lastSampleAt[z]) pendingKwh[z] += r.power * (double)(at.upMs - lastSampleAt[z]) / 3.6e9;   // W x ms -> kWh
    lastSampleAt[z] = at.upMs;
    bool newAlert = checkZone(z, r, at);
    if (!sendNow && !newAlert) continue;   // a new alert also saves the reading that caused it

    Item item = {};
    item.zone = z;
    item.at = at;
    item.r = r;
    item.kwh = pendingKwh[z];
    bool stored = pushItem(readingQueue, item);
    if (stored) pendingKwh[z] = 0;
    logf("Zone %d %-10s %6.1f V %6.2f A %6.2f kW  %s  %s (%d waiting)", z + 1, run.serial[z].c_str(),
         r.voltage, r.current, r.power / 1000, at.epochMs ? isoTime(at.epochMs).c_str() : "(waiting for internet time)",
         stored ? "stored" : "storage full - energy is kept for the next reading", itemCount(readingQueue));
  }
}

// ───────────────────────────── Cloud: MQTT or HTTPS (M3F4 + M4F1) ─────────────────────────────
// Everything from here to netTask() is used only by netTask().
WiFiClientSecure mqttTls;
PubSubClient mqttClient(mqttTls);
uint32_t requestNumber;
unsigned long waitingFor = 0;    // number of the message we want an answer to
int replyStatus = 0;
String replyText;
unsigned long lastMqttTry = 0;

// The bridge answers "<number> <status> <text>", for example "42 200 1001".
void onMqttMessage(char* topic, byte* payload, unsigned int length) {
  char text[200];
  if (length >= sizeof text) return;
  memcpy(text, payload, length);
  text[length] = 0;
  unsigned long number;
  int status, textStart = 0;
  if (sscanf(text, "%lu %d %n", &number, &status, &textStart) < 2) return;
  if (!waitingFor || number != waitingFor) return;   // an old answer
  replyStatus = status;
  replyText = textStart ? text + textStart : "";
  waitingFor = 0;
}

bool mqttReady() {
  if (mqttClient.connected()) return true;
  if (lastMqttTry && millis() - lastMqttTry < CLOUD_RETRY_MS) return false;
  logf("Connecting to MQTT broker %s...", run.mqttHost.c_str());
  bool ok = mqttClient.connect(("energyiq-" + run.meterId).c_str(), run.mqttUser.c_str(), run.mqttPass.c_str());
  lastMqttTry = millis();
  if (!ok) {
    int state = mqttClient.state();
    char tlsError[100] = "";
    mqttTls.lastError(tlsError, sizeof tlsError);
    logf("MQTT not connected (code %d%s) %s", state,
         state == 4 || state == 5 ? ": check mqttuser and mqttpass" : "", tlsError);
    return false;
  }
  if (!mqttClient.subscribe(("energyiq/v1/" + run.meterId + "/ack").c_str(), 1)) {
    mqttClient.disconnect();
    return false;
  }
  logf("MQTT connected (encrypted).");
  return true;
}

// Both return the HTTP status from Supabase (200 = saved), or a negative number if there was no answer.
int mqttRequest(const char* kind, const String& body, String& reply) {
  if (!mqttReady()) return -1;
  uint32_t number = ++requestNumber;
  String topic = "energyiq/v1/" + run.meterId + "/" + kind + "/" + String(number);
  replyStatus = 0;
  waitingFor = number;
  if (!mqttClient.publish(topic.c_str(), body.c_str())) { waitingFor = 0; return -1; }
  unsigned long start = millis();
  while (!replyStatus && millis() - start < CLOUD_WAIT_MS && mqttClient.loop()) vTaskDelay(pdMS_TO_TICKS(10));
  waitingFor = 0;
  reply = replyText;
  return replyStatus ? replyStatus : -2;
}

int httpsRequest(const char* kind, const String& body, String& reply) {
  const char* function = strcmp(kind, "reading") == 0 ? "ingest_device_reading"
                       : strcmp(kind, "alert") == 0   ? "ingest_device_alert" : "get_device_limits";
  WiFiClientSecure tls;
  tls.setCACert(ROOT_CA);
  HTTPClient http;
  http.setTimeout(8000);
  if (!http.begin(tls, String(SUPABASE_URL) + "/rest/v1/rpc/" + function)) return -1;
  http.addHeader("apikey", SUPABASE_KEY);
  http.addHeader("Content-Type", "application/json");
  int status = http.POST(body);
  reply = status > 0 ? http.getString() : String("");
  reply.replace("\"", "");
  http.end();
  return status;
}

int cloudRequest(const char* kind, const String& body, String& reply) {
  return run.mqttHost.length() ? mqttRequest(kind, body, reply) : httpsRequest(kind, body, reply);
}

// These answers never change if we try again. Any other error is temporary.
bool refused(int status) { return status == 400 || status == 403 || status == 409 || status == 422; }

void explainError(const char* what, int z, int status, const String& reply) {
  static unsigned long lastText = 0;
  if (!refused(status) && lastText && millis() - lastText < 10000) return;   // not the same text every 3 s
  lastText = millis();
  if (status == 403) {
    logf("  zone %d %s REJECTED: the cloud does not know serial '%s' with this key.", z + 1, what, run.serial[z].c_str());
    logf("  Check in the app (Settings > Devices & Meters > tap the device):");
    logf("   - serial is EXACTLY the same (capital letters matter: ESP32-005 is not esp32-005)");
    logf("   - the API key belongs to THAT device (use the copy icon)");
    logf("   - device status is Active.   Fix it with:  zone <1-3> <serial> <apikey>  then  restart");
  } else if (refused(status)) {
    logf("  zone %d %s refused (%d) %s", z + 1, what, status, reply.substring(0, 120).c_str());
  } else if (status == 404) {
    logf("  zone %d %s not saved: run supabase/003_cat_b.sql in Supabase first. Kept, trying again.", z + 1, what);
  } else if (status == -2 && run.mqttHost.length()) {
    logf("  zone %d %s: no answer. Is the bridge (run_bridge.bat) open? Kept, trying again.", z + 1, what);
  } else {
    logf("  zone %d %s not saved (%d). Kept, trying again.", z + 1, what, status);
  }
}

String deviceJson(int z) {
  return "{\"p_serial\":\"" + run.serial[z] + "\",\"p_api_key\":\"" + run.key[z] + "\"";
}

int sendAlert(const Item& item, String& reply) {
  char values[160];
  snprintf(values, sizeof values, ",\"p_timestamp\":\"%s\",\"p_alert_type\":\"%s\",\"p_value\":%.2f,\"p_limit\":%.1f}",
           isoTime(realTime(item.at)).c_str(), ALERT_NAMES[item.type], item.value, item.limit);
  return cloudRequest("alert", deviceJson(item.zone) + values, reply);
}

int sendReading(const Item& item, String& reply) {
  char values[240];
  snprintf(values, sizeof values,
           ",\"p_timestamp\":\"%s\",\"p_voltage\":%.2f,\"p_current\":%.3f,\"p_power\":%.2f,"
           "\"p_energy_kwh\":%.7f,\"p_power_factor\":%.3f}",
           isoTime(realTime(item.at)).c_str(), item.r.voltage, item.r.current, item.r.power, item.kwh, item.r.pf);
  return cloudRequest("reading", deviceJson(item.zone) + values, reply);
}

// Sends the oldest alert, or the oldest reading if there are no alerts.
// Returns false if it must be tried again later.
bool sendNext() {
  Item item;
  String reply;
  bool isAlert = peekItem(alertQueue, item);
  if (!isAlert && !peekItem(readingQueue, item)) return true;
  const char* what = isAlert ? "ALERT" : "reading";
  int status = isAlert ? sendAlert(item, reply) : sendReading(item, reply);
  if (status != 200) {
    explainError(what, item.zone, status, reply);
    if (!refused(status)) return false;
  } else {
    logf("  zone %d %s of %s -> saved (%s)", item.zone + 1, what, isoTime(realTime(item.at)).c_str(),
         run.mqttHost.length() ? "MQTT" : "HTTPS");
  }
  popItem(isAlert ? alertQueue : readingQueue);
  return true;
}

// Gets the limits from the app (Settings > Thresholds) and saves them in flash,
// so the edge check uses the same limits when there is no internet.
bool refreshLimits(int z) {
  String reply;
  int status = cloudRequest("limits", deviceJson(z) + "}", reply);
  Limits l;
  if (status != 200) {
    explainError("limits", z, status, reply);
    return refused(status);
  }
  if (sscanf(reply.c_str(), "%f,%f,%f", &l.vMin, &l.vMax, &l.aMax) != 3 || !validLimits(l)) {
    logf("  zone %d: the limits from the app are not valid, keeping the old ones.", z + 1);
    return true;
  }
  Limits old = getLimits(z);
  if (l.vMin == old.vMin && l.vMax == old.vMax && l.aMax == old.aMax) return true;
  xSemaphoreTake(dataLock, portMAX_DELAY);
  limits[z] = l;
  xSemaphoreGive(dataLock);
  saveLimits(z, l);
  logf("  zone %d new limits from the app: %.0f-%.0f V, max %.1f A (saved to flash)", z + 1, l.vMin, l.vMax, l.aMax);
  return true;
}

void netTask(void*) {
  bool timeStarted = false;
  unsigned long retryAt = 0, limitsAt[MAX_ZONES] = {0};
  bool waiting = false, limitsDone[MAX_ZONES] = {false};
  requestNumber = esp_random() & 0x3FFFFFFF;   // random start: an answer from before a restart never matches
  if (run.mqttHost.length()) {
    mqttTls.setCACert(ROOT_CA);
    mqttTls.setHandshakeTimeout(15);
    mqttClient.setServer(run.mqttHost.c_str(), run.mqttPort);
    mqttClient.setCallback(onMqttMessage);
    mqttClient.setBufferSize(1024);
    mqttClient.setSocketTimeout(8);
    mqttClient.setKeepAlive(30);
  }
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(20));
    if (WiFi.status() != WL_CONNECTED) continue;
    if (!timeStarted) {
#if WOKWI
      sntp_set_sync_interval(60000);   // the simulator's clock can run slow: correct it every minute
#endif
      configTime(0, 0, "pool.ntp.org", "time.google.com");
      timeStarted = true;
    }
    if (!timeReady) {
      if (time(nullptr) < 1767225600) continue;   // before 2026 = not set yet
      firstTimeOffset = epochMs() - upMs();
      timeReady = true;
      logf("Internet time is set: %s", isoTime(epochMs()).c_str());
    }
    if (run.mqttHost.length()) mqttClient.loop();
    if (waiting && millis() - retryAt < CLOUD_RETRY_MS) continue;
    waiting = false;

    bool ok = sendNext();
    for (int z = 0; ok && z < MAX_ZONES; z++) {
      if (!run.serial[z].length() || (limitsDone[z] && millis() - limitsAt[z] < LIMITS_REFRESH_MS)) continue;
      ok = refreshLimits(z);
      limitsDone[z] = ok;
      limitsAt[z] = millis();
      break;   // one at a time, so alerts never wait long
    }
    if (!ok) { waiting = true; retryAt = millis(); }
  }
}

// ───────────────────────────── Button + LEDs ─────────────────────────────
// The button is watched by an interrupt, so a 5 s hold is never missed.
volatile unsigned long pressStart = 0;   // millis() when the button went down, 0 = up
volatile bool resetRequested = false;    // set when a hold of 5 s+ was released

void IRAM_ATTR onButtonChange() {
  if (digitalRead(BUTTON_PIN) == LOW) {
    if (!pressStart) pressStart = millis();
  } else {
    if (pressStart && millis() - pressStart >= RESET_HOLD_MS) resetRequested = true;
    pressStart = 0;
  }
}

void checkButton() {
  if (resetRequested) factoryReset();
  unsigned long start = pressStart;
  if (start) {
    unsigned long held = millis() - start;
    if (held > 300 && !buttonWarned) { logf("Button held - keep holding 5 s for FACTORY RESET..."); buttonWarned = true; }
    if (held >= RESET_HOLD_MS) factoryReset();
  } else if (buttonWarned) {
    logf("Button released - reset cancelled.");
    buttonWarned = false;
  }
}

// Blue: fast blink = setup mode, slow blink = connecting, steady on = WiFi connected.
// Red: on = a zone has a problem now (if "notify led" is on).
void updateLeds() {
  if (setupMode) digitalWrite(LED_PIN, (millis() / 150) % 2);
  else if (WiFi.status() != WL_CONNECTED) digitalWrite(LED_PIN, (millis() / 600) % 2);
  else digitalWrite(LED_PIN, HIGH);

  bool alarm = false;
  for (int z = 0; z < MAX_ZONES; z++)
    for (int t = 0; t < ALERT_TYPES; t++) alarm |= edge[z][t].active;
  digitalWrite(ALARM_PIN, alarm && cfg.notifyLed ? HIGH : LOW);
}

// ───────────────────────────── Main ─────────────────────────────
void setup() {
  Serial.begin(115200);
  pinMode(BUTTON_PIN, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(BUTTON_PIN), onButtonChange, CHANGE);
  pinMode(LED_PIN, OUTPUT);
  pinMode(ALARM_PIN, OUTPUT);
  analogReadResolution(12);
  flashLock = xSemaphoreCreateMutex();
  dataLock = xSemaphoreCreateMutex();
  delay(300);
  Serial.println("\n==============================");
  Serial.println("  EnergyIQ smart meter (ESP32)");
  Serial.println(WOKWI ? "  mode: Wokwi simulator (sliders = sensors)" : "  mode: real sensors");
  Serial.println("==============================");

  loadConfig();
  run = cfg;
  Serial.println("Settings loaded from flash.");
  printConfig();

  setupMode = run.ssid.length() == 0;
  if (setupMode) {
    Serial.println("\nSETUP MODE - no WiFi saved yet.");
#if WOKWI
    Serial.println("Type:  ssid Wokwi-GUEST   then   pass   then   zone 1 <serial> <apikey>   then   restart");
#else
    startHotspot();
#endif
    printHelp();
    return;
  }
  if (!zoneCount()) Serial.println("No zones yet - add one with: zone 1 <serial> <apikey>");
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  connectWifi();
  if (run.mqttHost.length() && (!run.mqttUser.length() || !run.mqttPass.length())) {
    Serial.println("MQTT needs a user name and password: set mqttuser and mqttpass, then type 'restart'.");
    Serial.println("Nothing is sent until then (measuring and edge alerts still work).");
  } else if (xTaskCreatePinnedToCore(netTask, "cloud", 16384, nullptr, 1, nullptr, 0) != pdPASS) {
    Serial.println("Not enough memory to start sending. Type 'restart'.");
  }
  Serial.println("Type 'help' for commands. Hold BOOT 5 s = factory reset.");
}

void loop() {
  readSerial();
  checkButton();
  updateLeds();
  delay(2);
  if (setupMode) {
#if !WOKWI
    dns.processNextRequest();
    server.handleClient();
#endif
    return;
  }
  checkWifi();
  if (millis() - lastSample >= SAMPLE_MS) {
    lastSample = millis();
    measureAll();
  }
}

// lib/core/config/ai_config.dart
// Where the EnergyIQ AI server runs (CAT C). Start it with ai/run_ai_server.bat.
// It only listens on this PC.

class AiConfig {
  static const serverUrl = 'http://127.0.0.1:8000';
  // The app asks the AI to check the newest readings this often (in the background).
  static const backgroundEvery = Duration(minutes: 5);
}

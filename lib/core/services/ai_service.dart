// lib/core/services/ai_service.dart
// CAT C: asks the EnergyIQ AI server (ai/ folder, Python) to analyse the user's data.
//
// The app sends its own login token. The AI server uses that token to read ONLY
// this user's readings from Supabase, runs the AI, saves new anomaly alerts
// (they appear in Alerts like the ESP32 alerts) and sends back the analysis +
// recommendations shown on the Analytics screen.
import 'dart:convert';
import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;
import 'package:supabase_flutter/supabase_flutter.dart';
import '../config/ai_config.dart';

class AiException implements Exception {
  final String message;
  AiException(this.message);
  @override String toString() => message;
}

class AiService {
  /// Newest REAL-data result (from the background check or the Analytics button).
  static final latest = ValueNotifier<AiResult?>(null);

  final http.Client _client;
  final String? Function() _token;
  AiService({http.Client? client, String? Function()? token})
      : _client = client ?? http.Client(),
        _token = token ?? (() => Supabase.instance.client.auth.currentSession?.accessToken);

  /// demo = true -> the AI runs on 21 days of simulated data and saves nothing.
  Future<AiResult> analyze({bool demo = false}) async {
    final token = _token();
    if (!demo && token == null) throw AiException('Log in first.');
    final http.Response res;
    try {
      res = await _client.post(
        Uri.parse('${AiConfig.serverUrl}/analyze'),
        headers: {
          'Content-Type': 'application/json',
          if (token != null) 'Authorization': 'Bearer $token',
        },
        body: jsonEncode({'demo': demo}),
      ).timeout(const Duration(seconds: 90));
    } catch (_) {
      throw AiException('The AI server is not running. Open ai\\run_ai_server.bat on this PC.');
    }
    final Map<String, dynamic> body;
    try {
      body = jsonDecode(res.body) as Map<String, dynamic>;
    } catch (_) {
      throw AiException('The AI server sent a bad answer (${res.statusCode}).');
    }
    if (res.statusCode != 200) throw AiException(body['error']?.toString() ?? 'AI error ${res.statusCode}');
    final result = AiResult.fromJson(body);
    if (!demo) latest.value = result;
    return result;
  }
}

// ── What the AI sends back ─────────────────────────────────────

double _d(dynamic v) => v is num ? v.toDouble() : 0.0;

/// M1F1: how one zone uses energy.
class AiProfile {
  final String deviceId;
  final String zoneName;
  final int days;
  final bool completeDays;
  final double totalKwh, avgDailyKwh, baseloadW;
  final double? weekdayAvgKwh, weekendAvgKwh, trendPct;
  final List<double> hourlyW; // 24 values, Oman time
  final int peakHour;

  AiProfile.fromJson(Map<String, dynamic> j)
      : deviceId = j['device_id'] ?? '',
        zoneName = (j['zone_name'] ?? j['device_id'] ?? '-').toString(),
        days = (j['days'] as num?)?.toInt() ?? 0,
        completeDays = j['complete_days'] == true,
        totalKwh = _d(j['total_kwh']),
        avgDailyKwh = _d(j['avg_daily_kwh']),
        baseloadW = _d(j['baseload_w']),
        weekdayAvgKwh = (j['weekday_avg_kwh'] as num?)?.toDouble(),
        weekendAvgKwh = (j['weekend_avg_kwh'] as num?)?.toDouble(),
        trendPct = (j['trend_pct'] as num?)?.toDouble(),
        hourlyW = ((j['hourly_profile_w'] as List?) ?? const []).map(_d).toList(),
        peakHour = (j['peak_hour'] as num?)?.toInt() ?? 0;
}

/// M2F1 (spike) or M2F2 (pattern).
class AiAnomaly {
  final String deviceId, kind, severity, message, direction;
  final String? zoneName;
  final DateTime start;
  AiAnomaly.fromJson(Map<String, dynamic> j)
      : deviceId = j['device_id'] ?? '',
        kind = j['kind'] ?? '',
        severity = j['severity'] ?? 'low',
        message = j['message'] ?? '',
        direction = j['direction'] ?? 'high',
        zoneName = j['zone_name'],
        start = DateTime.tryParse(j['start'] ?? '') ?? DateTime.now();
}

/// M1F2 ('saving') or M1F3 ('anomaly').
class AiTip {
  final String category, priority, title, message;
  final String? deviceId, zoneName;
  final double? savingKwhMonth;
  AiTip.fromJson(Map<String, dynamic> j)
      : category = j['category'] ?? '',
        priority = j['priority'] ?? 'low',
        title = j['title'] ?? '',
        message = j['message'] ?? '',
        deviceId = j['device_id'],
        zoneName = j['zone_name'],
        savingKwhMonth = (j['est_saving_kwh_month'] as num?)?.toDouble();
}

class AiResult {
  final String mode; // 'real' or 'demo'
  final int savedAlerts, readings;
  final List<AiProfile> profiles;
  final List<AiAnomaly> anomalies;
  final List<AiTip> tips;
  final List<String> notes;
  final DateTime analysedAt;

  AiResult.fromJson(Map<String, dynamic> j)
      : mode = j['mode'] ?? 'real',
        savedAlerts = (j['saved_alerts'] as num?)?.toInt() ?? 0,
        readings = (j['readings'] as num?)?.toInt() ?? 0,
        profiles = ((j['profiles'] as List?) ?? const []).map((e) => AiProfile.fromJson(e as Map<String, dynamic>)).toList(),
        anomalies = ((j['anomalies'] as List?) ?? const []).map((e) => AiAnomaly.fromJson(e as Map<String, dynamic>)).toList(),
        tips = ((j['recommendations'] as List?) ?? const []).map((e) => AiTip.fromJson(e as Map<String, dynamic>)).toList(),
        notes = ((j['notes'] as List?) ?? const []).map((e) => e.toString()).toList(),
        analysedAt = DateTime.tryParse(j['analysed_at'] ?? '')?.toLocal() ?? DateTime.now();
}

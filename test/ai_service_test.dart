// CAT C: the app <-> AI server connection, with a pretend AI server.
import 'dart:convert';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:energyiq/core/services/ai_service.dart';
import 'package:energyiq/features/analytics/ai_insights.dart';

const _answer = {
  'mode': 'real', 'saved_alerts': 1, 'readings': 860, 'analysed_at': '2026-12-02T10:00:00Z',
  'profiles': [{
    'device_id': 'd1', 'zone_name': 'Kitchen', 'days': 3, 'complete_days': true,
    'total_kwh': 66.0, 'avg_daily_kwh': 22.0, 'baseload_w': 900.0, 'weekday_avg_kwh': 22.0,
    'weekend_avg_kwh': null, 'trend_pct': null, 'peak_hour': 13,
    'hourly_profile_w': [900, 900, 900, 900, 900, 900, 900, 900, 900, 900, 900, 900,
                         900, 1800, 900, 900, 900, 900, 900, 900, 900, 900, 900, 900],
  }],
  'anomalies': [{'device_id': 'd1', 'kind': 'spike', 'severity': 'high', 'direction': 'high',
                 'zone_name': 'Kitchen', 'start': '2026-12-02T13:10:00',
                 'message': 'AI: sudden usage spike on Wed 02 Dec at 13:10: 5,000 W'}],
  'recommendations': [
    {'category': 'anomaly', 'priority': 'high', 'title': 'Sudden spike on Wed 02 Dec at 13:10',
     'message': 'Usage jumped to 5,000 W.', 'device_id': 'd1', 'zone_name': 'Kitchen'},
    {'category': 'saving', 'priority': 'medium', 'title': 'High standby use - Kitchen',
     'message': 'Devices that are always on...', 'device_id': 'd1', 'est_saving_kwh_month': 162.0},
  ],
  'notes': ['Kitchen: Only 3 day(s) of data; need at least 7 to learn normal patterns.'],
};

void main() {
  setUp(() => AiService.latest.value = null);

  test('sends the login token, reads the answer and keeps the newest real result', () async {
    late http.Request sent;
    final ai = AiService(
      token: () => 'a.b.c',
      client: MockClient((req) async { sent = req; return http.Response(jsonEncode(_answer), 200); }),
    );
    final r = await ai.analyze();
    expect(sent.url.toString(), 'http://127.0.0.1:8000/analyze');
    expect(sent.headers['Authorization'], 'Bearer a.b.c');
    expect(jsonDecode(sent.body), {'demo': false});
    expect(r.profiles.single.zoneName, 'Kitchen');
    expect(r.profiles.single.hourlyW.length, 24);
    expect(r.anomalies.single.kind, 'spike');
    expect(r.tips.map((t) => t.category), ['anomaly', 'saving']);
    expect(r.savedAlerts, 1);
    expect(AiService.latest.value, same(r));
  });

  test('demo results are not kept as the real result', () async {
    final ai = AiService(token: () => null,
        client: MockClient((_) async => http.Response(jsonEncode({..._answer, 'mode': 'demo'}), 200)));
    final r = await ai.analyze(demo: true);
    expect(r.mode, 'demo');
    expect(AiService.latest.value, isNull);
  });

  test('clear messages when something is wrong', () async {
    final noLogin = AiService(token: () => null, client: MockClient((_) async => http.Response('{}', 200)));
    expect(noLogin.analyze(), throwsA(isA<AiException>()));

    final down = AiService(token: () => 'a.b.c', client: MockClient((_) async => throw Exception('refused')));
    await expectLater(down.analyze(),
        throwsA(predicate((e) => e is AiException && e.message.contains('run_ai_server.bat'))));

    final noSql = AiService(token: () => 'a.b.c',
        client: MockClient((_) async => http.Response('{"error":"run supabase/004_cat_c.sql in Supabase first"}', 404)));
    await expectLater(noSql.analyze(),
        throwsA(predicate((e) => e is AiException && e.message.contains('004_cat_c.sql'))));
  });

  testWidgets('Analytics AI section shows analysis, anomalies and recommendations', (tester) async {
    final ai = AiService(token: () => 'a.b.c',
        client: MockClient((_) async => http.Response(jsonEncode(_answer), 200)));
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: SingleChildScrollView(child: AiInsights(service: ai)))));
    await tester.pumpAndSettle();
    expect(find.text('Consumption analysis'), findsOneWidget);
    expect(find.text('Kitchen'), findsOneWidget);
    expect(find.textContaining('Sudden spike · HIGH'), findsOneWidget);
    expect(find.text('High standby use - Kitchen'), findsOneWidget);
    expect(find.textContaining('162 kWh / month'), findsOneWidget);
    expect(find.textContaining('1 new alert(s) sent to Alerts'), findsOneWidget);
    expect(find.textContaining('need at least 7'), findsOneWidget);
  });
}

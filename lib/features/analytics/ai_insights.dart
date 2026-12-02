// lib/features/analytics/ai_insights.dart
// CAT C on the Analytics screen: the AI's analysis + recommendations (report Figure 8).
//   M1F1 consumption analysis  ·  M2F1 / M2F2 anomalies  ·  M1F2 / M1F3 recommendations
import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import '../../core/services/ai_service.dart';
import '../../core/theme/app_theme.dart';
import '../../core/utils/format.dart';

class AiInsights extends StatefulWidget {
  final AiService? service;
  const AiInsights({super.key, this.service});
  @override State<AiInsights> createState() => _AiInsightsState();
}

class _AiInsightsState extends State<AiInsights> {
  late final AiService _ai = widget.service ?? AiService();
  bool _demo = false;
  bool _running = false;
  String? _error;
  AiResult? _demoResult;

  @override
  void initState() {
    super.initState();
    if (AiService.latest.value == null) _run();
  }

  Future<void> _run() async {
    if (_running) return;
    setState(() { _running = true; _error = null; });
    try {
      final r = await _ai.analyze(demo: _demo);
      if (_demo) _demoResult = r;
    } on AiException catch (e) {
      _error = e.message;
    } finally {
      if (mounted) setState(() => _running = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return ValueListenableBuilder<AiResult?>(
      valueListenable: AiService.latest,
      builder: (context, real, _) {
        final r = _demo ? _demoResult : real;
        return Container(
          margin: const EdgeInsets.fromLTRB(20, 12, 20, 0),
          padding: const EdgeInsets.all(16),
          decoration: BoxDecoration(color: AppColors.card, borderRadius: BorderRadius.circular(20),
              border: Border.all(color: AppColors.accent.withOpacity(0.4))),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            _header(),
            const SizedBox(height: 6),
            Row(children: [
              const Text('Demo data', style: TextStyle(fontSize: 11, color: AppColors.textSecondary)),
              Switch(value: _demo, activeColor: AppColors.accent,
                  onChanged: _running ? null : (v) { setState(() => _demo = v); if (v && _demoResult == null) _run(); }),
              Expanded(child: Text(
                _demo ? '21 days of simulated data, nothing saved' : 'Your real readings (last 21 days)',
                style: const TextStyle(fontSize: 10, color: AppColors.textTertiary))),
            ]),
            if (_error != null)
              Padding(padding: const EdgeInsets.only(top: 6),
                  child: Text(_error!, style: const TextStyle(fontSize: 12, color: AppColors.red))),
            if (r == null && _error == null && _running)
              const Padding(padding: EdgeInsets.all(20),
                  child: Center(child: CircularProgressIndicator(color: AppColors.accent))),
            if (r != null) ..._result(r),
          ]),
        );
      },
    );
  }

  Widget _header() => Row(children: [
    const Icon(Icons.psychology, color: AppColors.accent, size: 20),
    const SizedBox(width: 8),
    const Expanded(child: Text('AI analysis & recommendations',
        style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600, color: AppColors.textPrimary))),
    FilledButton.icon(
      onPressed: _running ? null : _run,
      style: FilledButton.styleFrom(backgroundColor: AppColors.accent, foregroundColor: Colors.black,
          padding: const EdgeInsets.symmetric(horizontal: 12), visualDensity: VisualDensity.compact),
      icon: _running
          ? const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 2, color: Colors.black))
          : const Icon(Icons.play_arrow, size: 16),
      label: const Text('Run AI', style: TextStyle(fontSize: 12)),
    ),
  ]);

  List<Widget> _result(AiResult r) {
    final status = r.mode == 'demo'
        ? 'DEMO · analysed ${DateFormat('HH:mm').format(r.analysedAt)}'
        : 'Analysed ${DateFormat('HH:mm').format(r.analysedAt)} · ${NumberFormat.decimalPattern().format(r.readings)} five-minute steps'
          '${r.savedAlerts > 0 ? ' · ${r.savedAlerts} new alert(s) sent to Alerts' : ''}';
    final anomalies = r.anomalies.where((a) => !(a.kind == 'pattern' && a.direction == 'low')).toList().reversed.toList();
    return [
      Text(status, style: const TextStyle(fontSize: 10, color: AppColors.textSecondary)),
      for (final n in r.notes)
        Padding(padding: const EdgeInsets.only(top: 4),
            child: Text('• $n', style: const TextStyle(fontSize: 11, color: AppColors.accentAmber))),

      _title('Consumption analysis', 'M1F1'),
      if (r.profiles.isEmpty) _empty('No zone has readings yet.'),
      for (final p in r.profiles) _profile(p),

      _title('Anomalies found', 'M2F1 · M2F2'),
      if (anomalies.isEmpty) _empty('No sudden spikes or unusual patterns found.'),
      for (final a in anomalies.take(6)) _anomaly(a),

      _title('Recommendations', 'M1F2 · M1F3'),
      if (r.tips.isEmpty) _empty('No recommendations yet.'),
      for (final t in r.tips) _tip(t),
    ];
  }

  Widget _title(String text, String code) => Padding(
    padding: const EdgeInsets.only(top: 16, bottom: 8),
    child: Row(children: [
      Text(text, style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600, color: AppColors.textPrimary)),
      const SizedBox(width: 8),
      Container(
        padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
        decoration: BoxDecoration(color: AppColors.bg3, borderRadius: BorderRadius.circular(6)),
        child: Text(code, style: const TextStyle(fontSize: 9, color: AppColors.textSecondary)),
      ),
    ]),
  );

  Widget _empty(String text) =>
      Text(text, style: const TextStyle(fontSize: 12, color: AppColors.textTertiary));

  Widget _profile(AiProfile p) {
    final maxW = p.hourlyW.fold(0.0, (m, v) => v > m ? v : m);
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.all(10),
      decoration: BoxDecoration(color: AppColors.bg3, borderRadius: BorderRadius.circular(12)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(p.zoneName, style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: AppColors.textPrimary)),
        const SizedBox(height: 4),
        Text(
          '${p.avgDailyKwh.toStringAsFixed(p.avgDailyKwh < 1 ? 3 : 1)} kWh/day over ${p.days} day(s)'
          '${p.completeDays ? '' : ' (partial days)'} · busiest ${p.peakHour.toString().padLeft(2, '0')}:00'
          ' · always-on ${p.baseloadW.toStringAsFixed(0)} W'
          '${p.weekdayAvgKwh != null && p.weekendAvgKwh != null ? ' · weekday ${p.weekdayAvgKwh!.toStringAsFixed(1)} / weekend ${p.weekendAvgKwh!.toStringAsFixed(1)} kWh' : ''}'
          '${p.trendPct != null ? ' · trend ${p.trendPct! >= 0 ? '+' : ''}${p.trendPct!.toStringAsFixed(0)}%' : ''}',
          style: const TextStyle(fontSize: 11, color: AppColors.textSecondary)),
        if (maxW > 0) ...[
          const SizedBox(height: 8),
          // average power for each hour of the day (0h ... 23h)
          SizedBox(height: 28, child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            for (var h = 0; h < p.hourlyW.length; h++)
              Expanded(child: Container(
                margin: const EdgeInsets.symmetric(horizontal: 0.5),
                height: 2 + 26 * (p.hourlyW[h] / maxW),
                color: h == p.peakHour ? AppColors.accentAmber : AppColors.accentBlue.withOpacity(0.6),
              )),
          ])),
          const Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
            Text('0h', style: TextStyle(fontSize: 8, color: AppColors.textTertiary)),
            Text('12h', style: TextStyle(fontSize: 8, color: AppColors.textTertiary)),
            Text('23h', style: TextStyle(fontSize: 8, color: AppColors.textTertiary)),
          ]),
        ],
      ]),
    );
  }

  Widget _anomaly(AiAnomaly a) => Padding(
    padding: const EdgeInsets.only(bottom: 8),
    child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Icon(a.kind == 'spike' ? Icons.bolt : Icons.timeline, size: 16, color: severityColor(a.severity)),
      const SizedBox(width: 8),
      Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('${a.kind == 'spike' ? 'Sudden spike' : 'Unusual pattern'} · ${a.severity.toUpperCase()}'
             '${a.zoneName != null ? ' · ${a.zoneName}' : ''}',
            style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: severityColor(a.severity))),
        Text(a.message.replaceFirst('AI: ', ''), style: const TextStyle(fontSize: 11, color: AppColors.textSecondary)),
      ])),
    ]),
  );

  Widget _tip(AiTip t) => Container(
    margin: const EdgeInsets.only(bottom: 8),
    padding: const EdgeInsets.all(10),
    decoration: BoxDecoration(
      color: AppColors.bg3, borderRadius: BorderRadius.circular(12),
      border: Border(left: BorderSide(color: severityColor(t.priority), width: 3)),
    ),
    child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        Icon(t.category == 'anomaly' ? Icons.warning_amber_rounded : Icons.eco_outlined, size: 14, color: severityColor(t.priority)),
        const SizedBox(width: 6),
        Expanded(child: Text(t.title, style: const TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: AppColors.textPrimary))),
      ]),
      const SizedBox(height: 4),
      Text(t.message, style: const TextStyle(fontSize: 11, color: AppColors.textSecondary)),
      if (t.savingKwhMonth != null && t.savingKwhMonth! > 0)
        Padding(padding: const EdgeInsets.only(top: 4),
            child: Text('Possible saving: about ${t.savingKwhMonth!.toStringAsFixed(0)} kWh / month',
                style: const TextStyle(fontSize: 10, color: AppColors.accent))),
    ]),
  );
}

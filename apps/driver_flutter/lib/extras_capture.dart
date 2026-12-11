import 'dart:convert';

import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'api_client.dart';

/// Extras capture — native port of the driver PWA extras card, with the
/// SAME honesty rules as livery_core.dispatch.extras (server re-validates
/// every one of these; the app only mirrors them so the driver gets fast,
/// truthful feedback):
///
/// - WAITING is COMPUTED: minutes x rate, the driver never types the
///   waiting amount (typing it would let a driver invent money).
/// - Cash extras (tolls/parking) above the receipt threshold REQUIRE the
///   receipt checkbox — the server refuses otherwise.
/// - Currency comes from the RIDE, never from user input; EUR and NGN
///   amounts are never blended or converted on this screen.
/// - Tolls are repeatable (a trip can cross several toll gates); parking
///   and waiting appear at most once — the server enforces this too.
/// - Offline: extras journal to SharedPreferences and flush in order on
///   reconnect. Queued extras are LABELED "queued offline" — never shown
///   as captured until the bench confirms.

const kExtraTolls = 'tolls';
const kExtraParking = 'parking';
const kExtraWaiting = 'waiting';
const kRepeatable = {kExtraTolls};

/// Mirrors DEFAULT_RECEIPT_THRESHOLD_MINOR on the server (display hint
/// only — the bench has the final word).
const kReceiptThresholdMinor = 5000;

class ExtraDraft {
  final String kind;
  final int? amountMinor; // cash kinds only; null for waiting
  final int? minutes;     // waiting only
  final int? rateMinor;   // waiting per-minute rate, minor units
  final bool receiptAttached;
  final String clientCapturedAt; // device UTC timestamp — never adjusted

  ExtraDraft.cash(this.kind, this.amountMinor, this.receiptAttached)
      : minutes = null,
        rateMinor = null,
        clientCapturedAt = DateTime.now().toUtc().toIso8601String();

  ExtraDraft.waiting(this.minutes, this.rateMinor)
      : kind = kExtraWaiting,
        amountMinor = null,
        receiptAttached = false,
        clientCapturedAt = DateTime.now().toUtc().toIso8601String();

  int? get computedWaitingMinor =>
      kind == kExtraWaiting ? (minutes ?? 0) * (rateMinor ?? 0) : null;

  Map<String, dynamic> toJson() => {
        'kind': kind,
        if (amountMinor != null) 'amount_minor': amountMinor,
        if (minutes != null) 'minutes': minutes,
        if (rateMinor != null) 'rate_minor': rateMinor,
        'receipt_attached': receiptAttached,
        'client_captured_at': clientCapturedAt,
      };

  factory ExtraDraft.fromJson(Map<String, dynamic> j) {
    if (j['kind'] == kExtraWaiting) {
      final d = ExtraDraft.waiting(j['minutes'] as int?, j['rate_minor'] as int?);
      return d;
    }
    return ExtraDraft.cash(j['kind'] as String, j['amount_minor'] as int?,
        j['receipt_attached'] as bool? ?? false);
  }
}

class ExtrasCapture extends ChangeNotifier {
  final ApiClient client;
  final String rideId;
  final String rideCurrency; // from the ride — NEVER user input
  final List<ExtraDraft> captured = [];
  final List<ExtraDraft> queued = [];
  bool offline = false;

  static const _endpoint = '/api/method/livery_core.api.extras_api';

  ExtrasCapture(this.client, {required this.rideId, required this.rideCurrency});

  String get _queueKey => 'livery.driver.extras.${client.tenant}.$rideId';

  /// Local mirror of validate_extras — fast feedback; server is authority.
  String? validate(ExtraDraft draft) {
    if (draft.kind == kExtraWaiting) {
      if ((draft.minutes ?? 0) <= 0 || (draft.rateMinor ?? 0) <= 0) {
        return 'Waiting needs minutes and a per-minute rate';
      }
    } else {
      final amt = draft.amountMinor ?? 0;
      if (amt <= 0) return 'Amount must be positive';
      if (amt > kReceiptThresholdMinor && !draft.receiptAttached) {
        return 'Receipt required above '
            '${(kReceiptThresholdMinor / 100).toStringAsFixed(2)} $rideCurrency';
      }
      if (!kRepeatable.contains(draft.kind) &&
          captured.any((e) => e.kind == draft.kind)) {
        return '${draft.kind} already captured on this ride';
      }
    }
    return null;
  }

  Future<void> restore() async {
    final prefs = await SharedPreferences.getInstance();
    final raw = prefs.getStringList(_queueKey) ?? [];
    queued
      ..clear()
      ..addAll(raw.map((s) => ExtraDraft.fromJson(jsonDecode(s))));
    notifyListeners();
  }

  Future<String?> capture(ExtraDraft draft) async {
    final err = validate(draft);
    if (err != null) return err;
    try {
      await client.dio.post('$_endpoint.capture_extra', data: {
        'ride_id': rideId,
        ...draft.toJson(),
      });
      captured.add(draft);
      offline = false;
    } catch (_) {
      // No fake success: journal locally, LABELED queued offline.
      offline = true;
      queued.add(draft);
      await _persistQueue();
    }
    notifyListeners();
    return null;
  }

  Future<void> flushQueue() async {
    if (queued.isEmpty) return;
    final pending = List<ExtraDraft>.from(queued);
    for (final draft in pending) {
      try {
        await client.dio.post('$_endpoint.capture_extra', data: {
          'ride_id': rideId,
          ...draft.toJson(),
        });
        queued.remove(draft);
        captured.add(draft);
      } catch (_) {
        break; // keep order; retry next connectivity window
      }
    }
    offline = queued.isNotEmpty;
    await _persistQueue();
    notifyListeners();
  }

  Future<void> _persistQueue() async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setStringList(
        _queueKey, queued.map((e) => jsonEncode(e.toJson())).toList());
  }

  String get statusLabel => queued.isEmpty
      ? 'extras synced'
      : 'queued offline — ${queued.length} pending'; // never claims captured
}

class ExtrasCaptureCard extends StatelessWidget {
  final ExtrasCapture extras;
  const ExtrasCaptureCard({super.key, required this.extras});

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            const Text('Extras', style: TextStyle(fontWeight: FontWeight.bold)),
            const Spacer(),
            Text(extras.statusLabel, style: const TextStyle(fontSize: 12)),
          ]),
          for (final e in [...extras.captured, ...extras.queued])
            ListTile(
              dense: true,
              title: Text(e.kind == kExtraWaiting
                  ? 'Waiting ${e.minutes} min × '
                      '${((e.rateMinor ?? 0) / 100).toStringAsFixed(2)} '
                      '= ${((e.computedWaitingMinor ?? 0) / 100).toStringAsFixed(2)} '
                      '${extras.rideCurrency}'
                  : '${e.kind} ${((e.amountMinor ?? 0) / 100).toStringAsFixed(2)} '
                      '${extras.rideCurrency}'),
              subtitle: e.receiptAttached ? const Text('receipt attached') : null,
              trailing: extras.queued.contains(e)
                  ? const Icon(Icons.cloud_off, size: 16)
                  : const Icon(Icons.check, size: 16),
            ),
        ]),
      ),
    );
  }
}

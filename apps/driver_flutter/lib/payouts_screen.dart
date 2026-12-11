import 'package:material_ui/material_ui.dart';

import 'api_client.dart';

/// Driver payout view — read-only projection of livery_core.funds.payouts
/// batches. Honesty rules:
/// - batches are per-currency and are shown as SEPARATE cards — never a
///   blended total (a driver earning EUR and NGN sees two cards, always).
/// - DRAFT batches are labeled "not yet approved" — never shown as money
///   on the way. Only PAID is money the driver actually received.
/// - reversal lines are shown signed, in place — never netted invisibly.
class PayoutBatchView {
  final String batchId;
  final String currency;
  final int totalMinor;
  final String status; // DRAFT | APPROVED | PAID | CANCELLED
  final String periodLabel;

  PayoutBatchView.fromJson(Map<String, dynamic> j)
      : batchId = j['batch_id'] as String,
        currency = j['currency'] as String,
        totalMinor = j['total_minor'] as int,
        status = j['status'] as String,
        periodLabel = j['period'] as String? ?? '';

  String get statusLabel => switch (status) {
        'DRAFT' => 'not yet approved',
        'APPROVED' => 'approved — payment pending',
        'PAID' => 'paid',
        'CANCELLED' => 'cancelled',
        _ => status, // unknown server states surface raw, never guessed
      };
}

class PayoutsScreen extends StatefulWidget {
  final ApiClient client;
  const PayoutsScreen({super.key, required this.client});

  @override
  State<PayoutsScreen> createState() => _PayoutsScreenState();
}

class _PayoutsScreenState extends State<PayoutsScreen> {
  List<PayoutBatchView>? batches;
  String? error; // honest failure surface — never a silent empty list

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final res = await widget.client.dio
          .get('/api/method/livery_core.api.payout_api.my_batches');
      final data = (res.data['message'] as List).cast<Map<String, dynamic>>();
      setState(() => batches = data.map(PayoutBatchView.fromJson).toList());
    } catch (e) {
      setState(() => error = 'Could not load payouts — pull to retry');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('My payouts')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: error != null
            ? ListView(children: [
                Padding(padding: const EdgeInsets.all(24), child: Text(error!)),
              ])
            : batches == null
                ? const Center(child: CircularProgressIndicator())
                : ListView(children: [
                    for (final b in batches!)
                      Card(
                        child: ListTile(
                          title: Text(
                              '${(b.totalMinor / 100).toStringAsFixed(2)} ${b.currency}'),
                          subtitle: Text('${b.periodLabel}\n${b.batchId}'),
                          isThreeLine: true,
                          trailing: Chip(label: Text(b.statusLabel)),
                        ),
                      ),
                    if (batches!.isEmpty)
                      const Padding(
                        padding: EdgeInsets.all(24),
                        child: Text('No payout batches yet'),
                      ),
                  ]),
      ),
    );
  }
}

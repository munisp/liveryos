import 'package:material_ui/material_ui.dart';

import 'api_client.dart';

/// Ride history + receipts + rating (Phase AT).
///
/// Honesty rules (mirrored from passenger_api.py):
/// - amounts are per-ride in the ride's own currency — no blended totals
/// - "quoted" vs "final" is labeled on every row; a quoted amount is
///   never presented as what the passenger paid
/// - rating is only offered on COMPLETED rides (server enforces too);
///   a failed rate shows an error, never fake-saves
class HistoryScreen extends StatefulWidget {
  final ApiClient client;
  final String passengerContact;
  const HistoryScreen({super.key, required this.client,
                       required this.passengerContact});

  @override
  State<HistoryScreen> createState() => _HistoryScreenState();
}

class _HistoryScreenState extends State<HistoryScreen> {
  static const _endpoint = '/api/method/livery_core.api.passenger_api';
  List<Map<String, dynamic>>? rides;
  String? error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final res = await widget.client.dio.get('$_endpoint.history',
          queryParameters: {'passenger_contact': widget.passengerContact});
      setState(() {
        rides = (res.data['message'] as List).cast<Map<String, dynamic>>();
        error = null;
      });
    } catch (_) {
      setState(() => error = 'Could not load rides — pull to retry');
    }
  }

  Future<void> _showReceipt(String rideId) async {
    try {
      final res = await widget.client.dio.get('$_endpoint.receipt',
          queryParameters: {
            'ride_id': rideId,
            'passenger_contact': widget.passengerContact,
          });
      if (!mounted) return;
      showDialog(
        context: context,
        builder: (_) => AlertDialog(
          title: Text('Receipt $rideId'),
          content: SingleChildScrollView(
            child: Text(res.data['message']['markdown'] as String),
          ),
        ),
      );
    } catch (_) {
      setState(() => error = 'Receipt unavailable — try again');
    }
  }

  Future<void> _rate(String rideId) async {
    int stars = 5;
    final tipCtrl = TextEditingController(text: '0');
    final ok = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Rate your ride'),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          StatefulBuilder(
            builder: (ctx, setLocal) => Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: [
                for (var i = 1; i <= 5; i++)
                  IconButton(
                    icon: Icon(i <= stars ? Icons.star : Icons.star_border),
                    onPressed: () => setLocal(() => stars = i),
                  ),
              ],
            ),
          ),
          TextField(
            controller: tipCtrl,
            keyboardType: TextInputType.number,
            decoration: const InputDecoration(
                labelText: 'Tip (major units, 0 for none)'),
          ),
        ]),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx, false),
              child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(ctx, true),
              child: const Text('Submit')),
        ],
      ),
    );
    if (ok != true) return;
    final tipMajor = double.tryParse(tipCtrl.text) ?? 0;
    try {
      await widget.client.dio.post('$_endpoint.rate_ride', data: {
        'ride_id': rideId,
        'passenger_contact': widget.passengerContact,
        'rating': stars,
        'tip_minor': (tipMajor * 100).round(),
      });
      await _load();
    } catch (_) {
      setState(() => error = 'Rating failed — nothing was saved');
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('My rides')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: error != null
            ? ListView(children: [
                Padding(padding: const EdgeInsets.all(24),
                    child: Text(error!)),
              ])
            : rides == null
                ? const Center(child: CircularProgressIndicator())
                : ListView(children: [
                    for (final r in rides!)
                      Card(
                        child: ListTile(
                          title: Text(
                              '${r['pickup_address']} → ${r['dropoff_address']}'),
                          subtitle: Text(
                              '${r['pickup_at']} · ${r['status']}\n'
                              '${((r['amount_minor'] ?? 0) / 100).toStringAsFixed(2)} '
                              '${r['currency']} '
                              '(${r['amount_label']})'
                              '${r['rating'] != null ? ' · ★${r['rating']}' : ''}'),
                          isThreeLine: true,
                          trailing: r['status'] == 'COMPLETED'
                              ? TextButton(
                                  onPressed: () => _rate(r['ride_id']),
                                  child: const Text('Rate'))
                              : null,
                          onTap: () => _showReceipt(r['ride_id']),
                        ),
                      ),
                    if (rides!.isEmpty)
                      const Padding(
                        padding: EdgeInsets.all(24),
                        child: Text('No rides yet'),
                      ),
                  ]),
      ),
    );
  }
}

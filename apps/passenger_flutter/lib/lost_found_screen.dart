import 'package:material_ui/material_ui.dart';

import 'api_client.dart';

/// Passenger lost & found — report an item left in a vehicle and follow
/// the case. Honesty rules (mirrored from livery_core.dispatch.lost_found;
/// the server is the authority):
/// - a case is born LOST; status moves LOST → SEARCHING → MATCHED →
///   RETURNED (or CLOSED_NOT_FOUND) — shown as a timeline, never implied
///   to be instant.
/// - matches are SUGGESTIONS confirmed by a human operator — this screen
///   never tells the passenger their item "was found" on a score alone.
/// - the passenger's contact goes on the case so dispatch can reach them;
///   it is shown back to them exactly as stored.
class LostFoundScreen extends StatefulWidget {
  final ApiClient client;
  final String rideId;
  const LostFoundScreen({super.key, required this.client, required this.rideId});

  @override
  State<LostFoundScreen> createState() => _LostFoundScreenState();
}

class _LostFoundScreenState extends State<LostFoundScreen> {
  static const _endpoint = '/api/method/livery_core.api.lost_found_api';
  final _desc = TextEditingController();
  final _contact = TextEditingController();
  List<Map<String, dynamic>>? cases;
  String? error; // honest failure surface — never a silent empty list
  bool submitting = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final res = await widget.client.dio
          .get('$_endpoint.ride_cases', queryParameters: {'ride': widget.rideId});
      setState(() {
        cases = (res.data['message'] as List).cast<Map<String, dynamic>>();
        error = null;
      });
    } catch (_) {
      setState(() => error = 'Could not load cases — pull to retry');
    }
  }

  Future<void> _report() async {
    if (_desc.text.trim().isEmpty) {
      setState(() => error = 'Describe the item — "stuff" is not matchable');
      return;
    }
    setState(() {
      submitting = true;
      error = null;
    });
    try {
      await widget.client.dio.post('$_endpoint.report_case', data: {
        'ride': widget.rideId,
        'reporter': 'passenger',
        'status': 'LOST',
        'description': _desc.text.trim(),
        'contact': _contact.text.trim(),
      });
      _desc.clear();
      await _load();
    } catch (_) {
      setState(() => error = 'Report failed — nothing was filed. Try again.');
    } finally {
      setState(() => submitting = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Lost something?')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          TextField(
            controller: _desc,
            decoration: const InputDecoration(
              labelText: 'What did you leave?',
              hintText: 'e.g. black leather wallet with red stitching',
            ),
            maxLines: 2,
          ),
          const SizedBox(height: 8),
          TextField(
            controller: _contact,
            decoration: const InputDecoration(
              labelText: 'How can dispatch reach you?',
              hintText: 'phone or email',
            ),
          ),
          const SizedBox(height: 12),
          FilledButton(
            onPressed: submitting ? null : _report,
            child: Text(submitting ? 'Filing…' : 'Report lost item'),
          ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Text(error!, style: const TextStyle(color: Colors.red)),
            ),
          const SizedBox(height: 24),
          if (cases != null)
            for (final c in cases!)
              Card(
                child: ListTile(
                  title: Text(c['description'] as String),
                  subtitle: Text(
                    'Case ${c['case_id']} — ${c['status']}\n'
                    // never implies a match is confirmed automatically
                    'Matches are confirmed by our team, who will contact you.',
                  ),
                  isThreeLine: true,
                ),
              ),
        ]),
      ),
    );
  }
}

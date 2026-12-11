import 'package:dio/dio.dart';
import 'package:file_picker/file_picker.dart';
import 'package:material_ui/material_ui.dart';

import 'api_client.dart';

/// Driver documents — licence/medical upload with honest verification
/// states. Rules mirrored from document_api.py:
/// - an upload is PENDING until a HUMAN reviews it — this screen NEVER
///   shows an upload as verified on its own
/// - a VERIFIED document can't be silently replaced (server refuses);
///   the screen explains that instead of failing cold
/// - expiry dates come from the DRIVER's input but compliance is computed
///   server-side (the sweep) — the app displays, it does not adjudicate
class DocumentsScreen extends StatefulWidget {
  final ApiClient client;
  final String driverId;
  const DocumentsScreen({super.key, required this.client, required this.driverId});

  @override
  State<DocumentsScreen> createState() => _DocumentsScreenState();
}

class _DocumentsScreenState extends State<DocumentsScreen> {
  static const _endpoint = '/api/method/livery_core.api.document_api';
  List<Map<String, dynamic>>? docs;
  String? error; // honest failure surface
  bool busy = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final res = await widget.client.dio.get('$_endpoint.my_documents',
          queryParameters: {'driver_id': widget.driverId});
      setState(() {
        docs = (res.data['message'] as List).cast<Map<String, dynamic>>();
        error = null;
      });
    } catch (_) {
      setState(() => error = 'Could not load documents — pull to retry');
    }
  }

  Future<void> _upload(String kind) async {
    final picked = await FilePicker.platform.pickFiles();
    if (picked == null) return; // user cancelled — nothing happened
    final file = picked.files.single;
    setState(() {
      busy = true;
      error = null;
    });
    try {
      // Upload the file itself via the bench file endpoint first.
      final upload = await widget.client.dio.post('/api/method/upload_file',
          data: FormData.fromMap({
            'file': await MultipartFile.fromFile(file.path!,
                filename: file.name),
            'is_private': 1,
          }));
      final fileUrl = upload.data['message']['file_url'] as String;
      final res = await widget.client.dio
          .post('$_endpoint.upload_driver_doc', data: {
        'driver_id': widget.driverId,
        'kind': kind,
        'file_url': fileUrl,
      });
      final msg = res.data['message'];
      if (msg['created'] != true) {
        setState(() => error = msg['reason'] as String? ??
            'Upload not accepted — see review console');
      }
      await _load();
    } catch (_) {
      setState(() => error = 'Upload failed — nothing was stored. Try again.');
    } finally {
      setState(() => busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('My documents')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.all(16), children: [
          for (final kind in ['licence', 'medical'])
            Card(
              child: ListTile(
                title: Text(kind == 'licence' ? 'Driving licence' : 'Medical'),
                subtitle: Text(_statusText(kind)),
                trailing: FilledButton(
                  onPressed: busy ? null : () => _upload(kind),
                  child: const Text('Upload'),
                ),
              ),
            ),
          if (error != null)
            Padding(
              padding: const EdgeInsets.only(top: 12),
              child: Text(error!, style: const TextStyle(color: Colors.red)),
            ),
          const Padding(
            padding: EdgeInsets.only(top: 16),
            child: Text(
              'Documents are reviewed by our compliance team. Uploading '
              'does not make you compliant — verification does.',
              style: TextStyle(fontSize: 12),
            ),
          ),
        ]),
      ),
    );
  }

  String _statusText(String kind) {
    final d = docs?.where((e) => e['kind'] == kind).firstOrNull;
    if (d == null) return 'No document on file';
    final expiry = d['expiry_date'] as String? ?? '';
    return switch (d['verification']) {
      'VERIFIED' => 'Verified${expiry.isNotEmpty ? ' — valid until $expiry' : ''}',
      'REJECTED' => 'Rejected — upload a new document',
      _ => 'Pending review — not yet verified', // never implies verified
    };
  }
}

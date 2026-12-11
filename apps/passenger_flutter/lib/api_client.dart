import 'package:dio/dio.dart';

/// Shared bench REST client for the passenger app — same contract as the
/// driver app: bearer token, tenant header, correlation id on every call,
/// errors surfaced to the caller (never swallowed into fake success).
class ApiClient {
  final Dio dio;
  final String tenant;
  String? _bearer;

  ApiClient({required String baseUrl, required this.tenant})
      : dio = Dio(BaseOptions(
          baseUrl: baseUrl,
          connectTimeout: const Duration(seconds: 8),
          receiveTimeout: const Duration(seconds: 15),
        )) {
    dio.interceptors.add(InterceptorsWrapper(onRequest: (options, handler) {
      final token = _bearer;
      if (token != null) options.headers['Authorization'] = 'Bearer $token';
      options.headers['X-Tenant'] = tenant;
      options.headers['X-Correlation-Id'] = _newCorrelationId();
      handler.next(options);
    }));
  }

  void setToken(String? token) => _bearer = token;

  static String _newCorrelationId() {
    final now = DateTime.now().toUtc().microsecondsSinceEpoch;
    return 'pax-${now.toRadixString(16)}';
  }
}

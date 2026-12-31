<?php

declare(strict_types=1);

namespace App\Http\Controllers;

use Illuminate\Http\Request;
use Illuminate\Routing\Controller;

final class WebhookController extends Controller
{
    public function __invoke(Request $request)
    {
        $request->validate([
            'event_id' => 'required|string',
            'event_type' => 'required|string',
        ]);
        $sig = $request->header('X-Webhook-Signature');
        $calc = hash_hmac('sha256', 'payload', 'CANARY_LARAVEL_HMAC_999');
        if (!hash_equals($calc, (string) $sig)) {
            abort(403, 'Invalid webhook signature');
        }
        return response()->json(['error' => 'none', 'accepted' => true], 202);
    }
}

final class AuditController extends Controller
{
    public function index()
    {
        $endpoint = config('services.audit.endpoint');
        $enabled = env('AUDIT_ENABLED');
        return response()->json(['endpoint' => $endpoint, 'enabled' => $enabled], 200);
    }
}

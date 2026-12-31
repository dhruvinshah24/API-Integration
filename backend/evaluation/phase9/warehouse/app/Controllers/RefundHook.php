<?php
namespace App\Controllers;
use Illuminate\Http\Request;
use Illuminate\Support\Facades\DB;
final class RefundHook {
    public function receive(Request $request) {
        $data = $request->validate(['bin'=>'required', 'units'=>'required|integer|min:1']);
        DB::table('bins')->where('id', $data['bin'])->increment('stock', $data['units']);
        return response()->noContent();
    }
}

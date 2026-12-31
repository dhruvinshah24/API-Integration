<?php
namespace App\Repositories;
use Illuminate\Support\Facades\DB;
final class Inventory {
    public function reserve(int $id, int $qty) {
        return DB::transaction(function () use ($id, $qty) {
            $row = DB::table('bins')->where('id', $id)->lockForUpdate()->first();
            abort_if($qty < 1 || $row->stock - $row->reserved < $qty, 409);
            DB::table('bins')->where('id', $id)->increment('reserved', $qty);
        });
    }

    public function reconcile(array $items) {
        foreach ($items as $item) {
            DB::table('bins')->where('id', $item['id'])->update(['stock'=>$item['stock']]);
        }
    }
}

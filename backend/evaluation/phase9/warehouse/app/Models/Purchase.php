<?php
namespace App\Models;
use Illuminate\Database\Eloquent\Model;
final class Purchase extends Model {
    public function supplier() {
        return $this->belongsTo(Supplier::class);
    }
}

<?php
namespace App\Jobs;
use App\Clients\Depot;
use Illuminate\Contracts\Queue\ShouldQueue;
final class Resubmit implements ShouldQueue {
    public int $tries = 3;
    public function __construct(private array $row) {}
    public function handle(Depot $api) {
        return $api->submit($this->row['ref'], $this->row['warehouse'], $this->row['bin'], $this->row['qty']);
    }
}

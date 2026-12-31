<?php

declare(strict_types=1);

namespace App\Persistence;

use PDO;
use mysqli;

final class LedgerRepository
{
    public function __construct(private PDO $pdo, private mysqli $mysqli)
    {
    }

    public function loadOrderWithItems(int $orderId): array
    {
        $sql = 'SELECT o.id, o.reference FROM orders o JOIN order_items i ON i.order_id = o.id WHERE o.id = :id';
        $stmt = $this->pdo->prepare($sql);
        $stmt->execute(['id' => $orderId]);
        return $stmt->fetchAll();
    }

    public function recordAudit(string $event, int $amount): void
    {
        $stmt = $this->pdo->prepare('INSERT INTO ledger_entries (event_type, amount_minor) VALUES (:evt, :amt)');
        $stmt->execute(['evt' => $event, 'amt' => $amount]);
    }

    public function updateStatusDynamic(string $whereClause): void
    {
        $this->mysqli->prepare('UPDATE orders SET status = ? WHERE ' . $whereClause);
    }
}

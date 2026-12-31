<?php

declare(strict_types=1);

namespace App\Repository;

use PDO;

final class OrderRepository
{
    private PDO $pdo;

    public function __construct(string $dsn)
    {
        $this->pdo = new PDO($dsn, 'app_user', 'super_secret_db_password_value');
    }

    public function findById(int $id): ?array
    {
        $stmt = $this->pdo->prepare('SELECT id, total_cents, status FROM orders WHERE id = :id');
        $stmt->execute(['id' => $id]);
        $row = $stmt->fetch();
        return is_array($row) ? $row : null;
    }

    public function insertOrder(string $reference, int $amount): void
    {
        $stmt = $this->pdo->prepare('INSERT INTO orders (reference, total_cents) VALUES (:ref, :amt)');
        $stmt->execute(['ref' => $reference, 'amt' => $amount]);
    }
}

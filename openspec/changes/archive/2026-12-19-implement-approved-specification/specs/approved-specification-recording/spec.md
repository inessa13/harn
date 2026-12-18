## ADDED Requirements

### Requirement: Schedule a confirmed revision

harn SHALL enqueue implementation in the same transaction that records the confirmed specification commit.

#### Scenario: Confirmation is replayed
- **WHEN** recording finishes for the same approval twice
- **THEN** only one implementation is scheduled for that confirmation

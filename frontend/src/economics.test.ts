// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { calculateEconomics } from './economics';

describe('calculateEconomics', () => {
  it('converts centners to tonnes and calculates results against entered costs', () => {
    expect(calculateEconomics({ area: 10, yieldPerHa: 40, price: 15_000, costs: [18_000, 12_000] })).toEqual({
      harvest: 40, revenue: 600_000, totalCosts: 300_000, balance: 300_000,
      costPerTon: 7_500, profitability: 100, breakEvenPrice: 7_500, breakEvenYield: 20,
    });
  });

  it('distinguishes missing costs from explicitly entered zero and protects zero denominators', () => {
    const empty = { area: 10, yieldPerHa: 0, price: 0 };
    expect(calculateEconomics({ ...empty, costs: [] })).toMatchObject({
      harvest: 0, revenue: 0, totalCosts: null, balance: null,
    });
    expect(calculateEconomics({ ...empty, costs: [0] })).toMatchObject({
      totalCosts: 0, balance: 0, costPerTon: null, profitability: null, breakEvenPrice: null, breakEvenYield: null,
    });
  });

  it('rejects zero area and negative inputs', () => {
    const input = { area: 10, yieldPerHa: 40, price: 15_000, costs: [18_000] };
    expect(calculateEconomics({ ...input, area: 0 })).toBeNull();
    expect(calculateEconomics({ ...input, yieldPerHa: -1 })).toBeNull();
    expect(calculateEconomics({ ...input, price: -1 })).toBeNull();
    expect(calculateEconomics({ ...input, costs: [-1] })).toBeNull();
  });

  it('does not report arithmetic floating-point dust as a negative balance', () => {
    expect(calculateEconomics({ area: 1, yieldPerHa: 10, price: 0.3, costs: [0.1, 0.2] })?.balance).toBe(0);
  });

  it('preserves a real sub-kopeck residual in the return calculation', () => {
    const result = calculateEconomics({ area: 1, yieldPerHa: 10, price: 1.004, costs: [1] });
    expect(result?.balance).toBeCloseTo(0.004, 10);
    expect(result?.profitability).toBeCloseTo(0.4, 10);
  });
});

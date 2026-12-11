type EconomicsInput = {
  area: number;
  yieldPerHa: number;
  price: number;
  costs: number[];
};

function isNonNegative(value: number): boolean {
  return Number.isFinite(value) && value >= 0;
}

function ratio(numerator: number, denominator: number): number | null {
  if (!denominator) return null;
  const value = numerator / denominator;
  return Number.isFinite(value) ? value : null;
}

export function normalizeBalance(balance: number, revenue: number, totalCosts: number): number {
  const roundingError = Number.EPSILON * 2 * Math.max(Math.abs(revenue), Math.abs(totalCosts));
  return Math.abs(balance) <= roundingError ? 0 : balance;
}

export function calculateEconomics({ area, yieldPerHa, price, costs }: EconomicsInput) {
  if (area <= 0 || ![area, yieldPerHa, price, ...costs].every(isNonNegative)) return null;

  const harvest = (yieldPerHa / 10) * area;
  const revenue = harvest * price;
  const costsPerHa = costs.length ? costs.reduce((sum, cost) => sum + cost, 0) : null;
  const totalCosts = costsPerHa === null ? null : costsPerHa * area;
  if (![harvest, revenue, totalCosts ?? 0].every(Number.isFinite)) return null;

  const balance = totalCosts === null ? null : normalizeBalance(revenue - totalCosts, revenue, totalCosts);
  const costPerTon = totalCosts === null ? null : ratio(totalCosts, harvest);
  return {
    harvest,
    revenue,
    totalCosts,
    balance,
    costPerTon,
    profitability: balance === null || totalCosts === null ? null : ratio(balance, totalCosts / 100),
    breakEvenPrice: costPerTon,
    breakEvenYield: costsPerHa === null ? null : ratio(costsPerHa, price / 10),
  };
}

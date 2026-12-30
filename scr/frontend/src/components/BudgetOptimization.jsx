import React from 'react';
import { budgetCategories, formatMoney, pricedSuggestions, toNumber } from './budgetDisplay';

const lodgingLevels = { economy: 'tiết kiệm', standard: 'tiêu chuẩn', premium: 'cao cấp' };

export default function BudgetOptimization({ optimization }) {
  if (!optimization || typeof optimization !== 'object') return null;

  const suggestions = pricedSuggestions(optimization);
  if (!suggestions.length) return null;
  const proposedTotal = toNumber(optimization.proposed_total);
  const savings = toNumber(optimization.estimated_savings);
  const showTotals = savings > 0 && !['unknown', 'zero'].includes(optimization.savings_status);
  const partial = optimization.is_complete === false || optimization.savings_status === 'partial';

  return (
    <section className="card budget-optimization-card mb-4" aria-labelledby="budget-optimization-title">
      <div className="card-body p-3 p-md-4">
        <h2 id="budget-optimization-title" className="h5 fw-bold mb-2">Gợi ý tối ưu kinh phí</h2>
            <p className="text-muted small mb-3">Phương án tham khảo · Chưa áp dụng vào lịch trình</p>
            {showTotals && (
              <dl className="budget-proposal-totals">
                <div>
                  <dt>{partial ? 'Tiết kiệm trên phần đã biết' : 'Tiết kiệm dự kiến gồm dự phòng'}</dt>
                  <dd>{formatMoney(savings)}</dd>
                </div>
                {proposedTotal !== null && (
                  <div>
                    <dt>{partial ? 'Dự toán đã biết sau tối ưu, gồm dự phòng' : 'Tổng sau tối ưu, gồm dự phòng'}</dt>
                    <dd>{formatMoney(proposedTotal)}</dd>
                  </div>
                )}
              </dl>
            )}
            <ul className="budget-suggestion-list">
              {suggestions.map((suggestion, index) => (
                <li className="budget-suggestion" key={index}>
                  <h3 className="h6 fw-bold mb-1">
                    {budgetCategories.find(category => category.key === suggestion.category)?.label || 'Chi phí khác'}
                  </h3>
                  <p className="mb-2">
                    {suggestion.description.replace(/phân khúc (economy|standard|premium)\b/g,
                      (_, level) => `phân khúc ${lodgingLevels[level]}`)}
                  </p>
                  <dl className="budget-suggestion-costs">
                    <div><dt>Hiện tại</dt><dd>{formatMoney(suggestion.current_cost)}</dd></div>
                    <div><dt>Sau thay đổi</dt><dd>{formatMoney(suggestion.alternative_cost)}</dd></div>
                    <div><dt>Tiết kiệm dự kiến</dt><dd>{formatMoney(suggestion.estimated_savings)}</dd></div>
                  </dl>
                </li>
              ))}
            </ul>

      </div>
    </section>
  );
}

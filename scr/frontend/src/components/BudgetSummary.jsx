import React from 'react';
import { budgetGapMessages, describeBudget, displayPriceNote, displayPriceSource, formatMoney, formatPercent, toNumber } from './budgetDisplay';

const widthPercent = value => `${Math.min(100, Math.max(0, value ?? 0))}%`;

function priceSources(items) {
  const sources = new Map();
  for (const { details } of items) {
    if (!details) continue;
    for (const { source, source_url: url } of [details, ...(details.charges || [])]) {
      if (typeof url === 'string' && /^https?:\/\//i.test(url)) {
        sources.set(url, { url, label: displayPriceSource(source) || url });
      } else if (source) {
        sources.set(source, { label: displayPriceSource(source) });
      }
    }
  }
  return [...sources.values()];
}

function BudgetDetails({ summary, groups, unknownCount, days, complete }) {
  const reserveRate = toNumber(summary.reserve_rate);
  const notes = [...new Set((Array.isArray(summary.pricing_notes) ? summary.pricing_notes : [])
    .filter(note => typeof note === 'string' && note.trim()).map(displayPriceNote))];
  const expenseGroups = groups.filter(group => group.key !== 'reserve' && (group.visible ||
    group.items.some(item => item.amount > 0 || item.partial || item.unknown || group.key === 'sightseeing')));
  const gaps = budgetGapMessages(summary, days);
  const incompleteItems = groups.flatMap(group => group.items.filter(item => item.unknown || item.partial)
    .map(item => [item.day != null && `Ngày ${item.day}`, group.label, item.name,
      item.unknown ? 'Chưa xác định chi phí' : 'Chỉ có phần chi phí đã biết'].filter(Boolean).join(' · ')));
  const missingDetails = [...new Set([...gaps, ...incompleteItems])];

  return (
    <details className="budget-details">
      <summary>Xem chi tiết dự toán</summary>
      <div className="budget-details-content">
        <dl className="budget-calculation">
          <div><dt>Tổng chi phí hoạt động</dt><dd>{formatMoney(summary.subtotal)}</dd></div>
          <div>
            <dt>Công thức tính</dt>
            <dd>
              Tổng dự toán = chi phí hoạt động + dự phòng.
              {reserveRate !== null && <> Dự phòng = chi phí hoạt động × {formatPercent(reserveRate * 100)}.</>}
            </dd>
          </div>
        </dl>
        {!complete && (
          <div className="small text-muted">
            <strong>Khoản còn thiếu hoặc cần xác nhận</strong>
            {missingDetails.length > 0 ? (
              <ul className="budget-detail-notes">{missingDetails.map(text => <li key={text}>{text}</li>)}</ul>
            ) : (
              <p className="mb-0">
                {groups.some(group => group.partial)
                  ? groups.filter(group => group.partial).map(group => group.label).join(', ') + ' còn thiếu dữ liệu.'
                  : 'Bản dự toán chưa ghi rõ khoản còn thiếu.'}
              </p>
            )}
          </div>
        )}
        {expenseGroups.map(group => {
          const sources = priceSources(group.items);
          const expenses = group.items.filter(item => item.amount !== 0 || group.key === 'sightseeing' ||
            item.partial || item.unknown);
          return (
            <details className="budget-expense-details" key={group.key}>
              <summary>
                <span className="budget-expense-heading">
                  <span>{group.label}</span>
                  <strong>{formatMoney(group.amount)}</strong>
                </span>
              </summary>
              {expenses.length > 0 && (
                <ul className="budget-expense-list">
                  {expenses.map((item, index) => (
                    <li key={index}>
                      <span>{item.day != null && `Ngày ${item.day} · `}{item.name}</span>
                      <span>
                        {formatMoney(item.amount)}
                        {item.partial && item.amount !== null && <small>Phần chi phí đã biết</small>}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
              {!expenses.length && <p className="mb-2 text-muted small">Chưa có chi tiết theo hoạt động.</p>}
              {sources.length > 0 && (
                <div className="small text-muted">
                  <strong>Nguồn dữ liệu giá</strong>
                  <ul className="budget-detail-notes">
                    {sources.map(({ url, label }) => (
                      <li key={url || label}>
                        {url ? <a href={url} target="_blank" rel="noreferrer">{label}</a> : label}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </details>
          );
        })}
        {unknownCount > 0 && missingDetails.length === 0 && (
          <p className="small text-muted mb-0">
            Bản dự toán ghi nhận {unknownCount} khoản chưa xác định chi phí.
          </p>
        )}
        {notes.length > 0 && (
          <div className="small text-muted">
            <strong>Ghi chú giá tham khảo</strong>
            <ul className="budget-detail-notes">{notes.map(note => <li key={note}>{note}</li>)}</ul>
          </div>
        )}
      </div>
    </details>
  );
}

export default function BudgetSummary({ summary, days = [] }) {
  if (!summary || typeof summary !== 'object') return null;
  const { budget, total, over, complete, balance, unknownCount, groups, utilization } = describeBudget(summary, days);
  const status = over ? 'over' : complete ? 'complete' : 'incomplete';
  const statusLabel = over
    ? complete ? 'Vượt ngân sách' : 'Chi phí đã biết vượt ngân sách'
    : complete ? 'Trong ngân sách' : 'Chưa đủ dữ liệu để kết luận';
  const balanceLabel = over ? 'Vượt ngân sách' : complete ? 'Ngân sách còn lại' : 'Ngân sách còn lại tạm tính';
  const metrics = [
    ['Ngân sách', budget],
    [complete ? 'Tổng dự toán gồm dự phòng' : 'Tổng dự toán đã biết, gồm dự phòng', total, 'budget-metric-total'],
    [balanceLabel, balance],
    ['Kinh phí dự phòng', summary.reserve_amount]
  ];
  const chart = groups.filter(group => group.visible);

  return (
    <section className="card budget-summary-card mb-3" aria-labelledby="budget-summary-title">
      <div className="card-body p-3 p-md-4">
        <h2 id="budget-summary-title" className="h4 fw-bold mb-3">Tổng quan kinh phí</h2>
        <dl className="budget-metrics">
          {metrics.map(([label, amount, className = '']) => (
            <div className={`budget-metric ${className}`} key={label}>
              <dt>{label}</dt>
              <dd>{formatMoney(amount)}</dd>
            </div>
          ))}
        </dl>

        <p className={`budget-status budget-status-${status}`} role="status">
          <strong>{statusLabel}.</strong>
          {!complete && (
            <span>
              {' '}{unknownCount > 0 ? `Còn ${unknownCount} khoản chưa xác định chi phí.` : 'Dự toán còn thiếu dữ liệu.'}
              {over && ' Tổng thực tế có thể cao hơn.'}
            </span>
          )}
        </p>

        <div className="budget-progress-label">
          <span>Tỷ lệ sử dụng ngân sách</span>
          <strong>{utilization === null ? 'Chưa xác định' : formatPercent(utilization)}</strong>
        </div>
        <div
          className="progress budget-progress"
          role="progressbar"
          aria-label="Tỷ lệ sử dụng ngân sách"
          aria-valuenow={utilization === null ? undefined : Math.min(100, Math.max(0, Math.round(utilization)))}
          aria-valuetext={utilization === null ? 'Chưa xác định' : formatPercent(utilization)}
        >
          <div className={`progress-bar budget-progress-${status}`} style={{ width: widthPercent(utilization) }} />
        </div>

        {chart.length > 0 && <div className="budget-breakdown">
          <h3 className="h6 fw-bold">Cơ cấu chi phí</h3>
          <ul className="budget-breakdown-list">
            {chart.map(group => (
              <li className="budget-breakdown-row" key={group.key}>
                <span className="budget-category-label">{group.label}</span>
                <div className="progress budget-category-track" aria-hidden="true">
                  <div className="progress-bar" style={{ width: widthPercent(group.percent), backgroundColor: group.color }} />
                </div>
                <span className="budget-category-value">
                  <strong>{formatMoney(group.amount)}</strong>
                  {group.percent !== null && (
                    <small>{group.partial && 'Phần đã biết · '}{formatPercent(group.percent)}</small>
                  )}
                </span>
              </li>
            ))}
          </ul>
        </div>}

        <BudgetDetails summary={summary} groups={groups} unknownCount={unknownCount} days={days} complete={complete} />
      </div>
    </section>
  );
}

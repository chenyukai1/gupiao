/**
 * A股多策略选股系统 - 前端交互逻辑
 */

// ── 全局状态 ──
let state = {
    strategies: [],
    currentView: null,    // {type: 'strategy', id: '#01'} or {type: 'cross', min: 3}
    currentStocks: [],
    sortCol: '',
    sortDir: 'desc',
    catColors: {
        'A-趋势': '#548235', 'B-回归': '#ED7D31', 'C-量价': '#7030A0',
        'D-基本面': '#BF8F00', 'E-多因子': '#C00000',
    },
    // 每个策略对应的额外列 (基础列: 代码,名称,行业,现价,涨跌%,PE,PB,ROE%,净利润(亿))
    strategyColumns: {
        '#01': ['MA5', 'MA10', 'MA20', 'MA60', 'MA5偏离%'],
        '#02': ['DIF', 'DEA', 'MACD柱', 'MA60'],
        '#03': ['上轨', '中轨', '下轨', '布林位置%'],
        '#04': ['RSI14'],
        '#05': ['下轨', '中轨', '布林位置%'],
        '#06': ['BIAS20', 'MA20'],
        '#07': ['量比', '5日均量(万手)', '20日高点'],
        '#08': ['MA20', '缩量比', 'MA20偏离%'],
        '#09': ['EPS', 'BPS'],
        '#10': ['利润增速%', 'PEG'],
        '#11': ['毛利率%'],
        '#12': ['60日涨幅%', '排名'],
        '#13': ['60日波动率%', '排名'],
        'cross': ['命中数', '综合评分', '命中策略'],
    },
};

// ── 初始化 ──
document.addEventListener('DOMContentLoaded', () => {
    pollStatus();
    setupEventListeners();
});

function setupEventListeners() {
    // 表格过滤
    document.getElementById('tableFilter').addEventListener('input', debounce(filterTable, 200));
    // 全局搜索
    document.getElementById('globalSearch').addEventListener('input', debounce(globalSearch, 300));
    // 表头排序
    document.getElementById('tableHead').addEventListener('click', (e) => {
        const th = e.target.closest('th');
        if (!th || !th.dataset.sort) return;
        const col = th.dataset.sort;
        if (state.sortCol === col) {
            state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
        } else {
            state.sortCol = col;
            state.sortDir = 'desc';
        }
        sortAndRender();
    });
}

// ── 状态轮询 ──
function pollStatus() {
    fetch('/api/status')
        .then(r => r.json())
        .then(data => {
            if (data.status === 'ready') {
                state.strategies = data.strategies;
                renderStrategyList(data.strategies);
                renderStats(data.stats);
                document.getElementById('headerDate').textContent = `数据截止: ${data.max_date}`;
                document.getElementById('headerStats').textContent =
                    `${data.stats.total_stocks} 只股票 | 耗时 ${data.stats.elapsed}s`;
                document.getElementById('loadingScreen').classList.add('hidden');
                document.getElementById('mainContent').classList.remove('hidden');
            } else if (data.status === 'error') {
                document.getElementById('loadingScreen').innerHTML =
                    `<div class="text-center"><p class="text-red-500 text-lg">加载失败</p><p class="text-gray-500 mt-2">${data.error}</p><button onclick="rescan()" class="mt-4 bg-blue-500 text-white px-6 py-2 rounded-lg">重试</button></div>`;
            } else {
                setTimeout(pollStatus, 2000);
            }
        })
        .catch(err => {
            console.error('Status poll error:', err);
            setTimeout(pollStatus, 3000);
        });
}

// ── 渲染策略列表 ──
function renderStrategyList(strategies) {
    const container = document.getElementById('strategyList');
    let html = '';
    let lastCat = '';

    strategies.forEach(s => {
        if (s.category !== lastCat) {
            lastCat = s.category;
            const color = state.catColors[s.category] || '#666';
            html += `<div class="cat-header" style="color:${color}">${s.category}</div>`;
        }
        const color = state.catColors[s.category] || '#666';
        html += `
        <div class="strategy-card" data-id="${s.id}" onclick="selectStrategy('${s.id}')">
            <div class="strategy-dot" style="background:${color}"></div>
            <div class="s-info">
                <div class="s-name">${s.id} ${s.name}</div>
                <div class="s-desc" title="${s.desc}">${s.desc}</div>
            </div>
            <span class="s-count">${s.count}</span>
        </div>`;
    });

    container.innerHTML = html;
}

// ── 渲染统计 ──
function renderStats(stats) {
    document.getElementById('statsPanel').innerHTML = `
        <div class="flex justify-between"><span>总股票数</span><b>${stats.total_stocks}</b></div>
        <div class="flex justify-between"><span>ST股票</span><b>${stats.st_count}</b></div>
        <div class="flex justify-between"><span>≥2策略命中</span><b class="text-blue-600">${stats.multi_2}</b></div>
        <div class="flex justify-between"><span>≥3策略命中</span><b class="text-orange-600">${stats.multi_3}</b></div>
        <div class="flex justify-between"><span>耗时</span><b>${stats.elapsed}s</b></div>
    `;
}

// ── 选择策略 ──
function selectStrategy(id) {
    // 高亮侧边栏
    document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));
    document.querySelector(`.strategy-card[data-id="${id}"]`)?.classList.add('active');

    const sr = state.strategies.find(s => s.id === id);
    if (!sr) return;

    document.getElementById('panelTitle').textContent = `${id} ${sr.name}`;
    document.getElementById('panelDesc').textContent = sr.desc;
    document.getElementById('panelCount').textContent = `${sr.count} 只`;
    document.getElementById('tableFilter').value = '';

    state.currentView = { type: 'strategy', id };
    state.sortCol = '';
    state.sortDir = 'desc';

    fetch(`/api/strategy/${encodeURIComponent(id)}`)
        .then(r => r.json())
        .then(data => {
            state.currentStocks = data.stocks;
            buildTable(id, data.stocks);
        });
}

// ── 多策略交叉 ──
function showCross(min) {
    min = min || 3;
    document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));

    document.getElementById('panelTitle').textContent = `✦ 多策略交叉分析 (≥${min}个策略)`;
    document.getElementById('panelDesc').textContent = `同时被${min}个及以上策略命中的股票`;
    document.getElementById('tableFilter').value = '';

    state.currentView = { type: 'cross', min };

    fetch(`/api/cross?min=${min}`)
        .then(r => r.json())
        .then(data => {
            state.currentStocks = data.stocks;
            document.getElementById('panelCount').textContent = `${data.count} 只`;
            buildTable('cross', data.stocks);
        });
}

// ── 构建表格 ──
function buildTable(viewId, stocks) {
    const extraCols = state.strategyColumns[viewId] || [];
    const baseCols = ['代码', '名称', '行业', '现价', '涨跌%', 'PE', 'PB', 'ROE%', '净利润(亿)'];

    // 如果是交叉视图, 加上命中相关列
    const allCols = viewId === 'cross'
        ? ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '综合评分', '命中策略']
        : [...baseCols, ...extraCols];

    // 渲染表头
    const thead = document.getElementById('tableHead');
    thead.innerHTML = '<tr>' + allCols.map(col => {
        const isNum = !['代码', '名称', '行业', '命中策略'].includes(col);
        const align = isNum ? 'text-right' : 'text-left';
        return `<th class="px-4 py-3 ${align} font-medium text-gray-600 cursor-pointer hover:text-gray-900" data-sort="${col}">${col} <span class="sort-arrow">↕</span></th>`;
    }).join('') + '</tr>';

    // 渲染数据
    renderTableBody(stocks);

    document.getElementById('stockTable').classList.remove('hidden');
    document.getElementById('emptyState').classList.add('hidden');
}

function renderTableBody(stocks) {
    const tbody = document.getElementById('tableBody');

    if (!stocks || stocks.length === 0) {
        tbody.innerHTML = `<tr><td colspan="20" class="text-center py-8 text-gray-400">暂无数据</td></tr>`;
        return;
    }

    tbody.innerHTML = stocks.map((s, i) => {
        const chg = s['涨跌%'];
        const chgClass = chg > 0 ? 'text-up' : chg < 0 ? 'text-down' : 'text-flat';
        const chgText = chg != null ? (chg > 0 ? '+' : '') + chg.toFixed(2) + '%' : '-';
        const price = s['现价'] != null ? s['现价'].toFixed(2) : '-';

        let extraHtml = '';
        const viewId = state.currentView?.type === 'cross' ? 'cross'
                     : state.currentView?.type === 'strategy' ? state.currentView.id : null;
        const extraCols = state.strategyColumns[viewId] || [];

        if (viewId === 'cross') {
            const hitN = s['命中数'] || 0;
            const hitClass = hitN >= 5 ? 'hit-5' : hitN >= 4 ? 'hit-4' : hitN >= 3 ? 'hit-3' : 'hit-2';
            extraHtml = `
                <td class="px-4 py-2.5 text-center"><span class="hit-badge ${hitClass}">${hitN}</span></td>
                <td class="px-4 py-2.5 text-right font-bold text-orange-600">${s['综合评分'] || 0}</td>
                <td class="px-4 py-2.5 text-xs text-gray-500 max-w-[200px] truncate" title="${s['命中策略'] || ''}">${s['命中策略'] || ''}</td>`;
        } else {
            extraCols.forEach(col => {
                const v = s[col];
                if (v == null) {
                    extraHtml += `<td class="px-4 py-2.5 text-right text-gray-400">-</td>`;
                } else if (typeof v === 'number') {
                    extraHtml += `<td class="px-4 py-2.5 text-right font-mono">${v.toFixed(2)}</td>`;
                } else {
                    extraHtml += `<td class="px-4 py-2.5 text-right">${v}</td>`;
                }
            });
        }

        return `<tr class="hover:bg-blue-50" onclick="showDetail('${s['代码']}')">
            <td class="px-4 py-2.5 font-mono text-blue-600 font-medium">${s['代码']}</td>
            <td class="px-4 py-2.5 font-medium">${s['名称']}</td>
            <td class="px-4 py-2.5 text-gray-500 text-xs">${s['行业'] || '-'}</td>
            <td class="px-4 py-2.5 text-right font-mono">${price}</td>
            <td class="px-4 py-2.5 text-right font-mono font-medium ${chgClass}">${chgText}</td>
            ${extraHtml}
        </tr>`;
    }).join('');
}

// ── 排序 ──
function sortAndRender() {
    if (!state.currentStocks.length) return;

    const col = state.sortCol;
    const dir = state.sortDir;

    state.currentStocks.sort((a, b) => {
        let va = a[col], vb = b[col];
        if (va == null) va = -Infinity;
        if (vb == null) vb = -Infinity;
        if (typeof va === 'string') return dir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va);
        return dir === 'asc' ? va - vb : vb - va;
    });

    renderTableBody(state.currentStocks);

    // Update sort indicators
    document.querySelectorAll('#tableHead th').forEach(th => {
        th.classList.remove('sorted');
        const arrow = th.querySelector('.sort-arrow');
        if (arrow) arrow.textContent = '↕';
        if (th.dataset.sort === col) {
            th.classList.add('sorted');
            if (arrow) arrow.textContent = dir === 'asc' ? '↑' : '↓';
        }
    });
}

// ── 表格过滤 ──
function filterTable() {
    const q = document.getElementById('tableFilter').value.toLowerCase();
    const filtered = q
        ? state.currentStocks.filter(s =>
            (s['代码'] || '').toLowerCase().includes(q) ||
            (s['名称'] || '').toLowerCase().includes(q) ||
            (s['行业'] || '').toLowerCase().includes(q))
        : state.currentStocks;
    renderTableBody(filtered);
    document.getElementById('panelCount').textContent = `${filtered.length} 只`;
}

// ── 全局搜索 ──
function globalSearch() {
    const q = document.getElementById('globalSearch').value.trim();
    if (!q) return;

    fetch(`/api/search?q=${encodeURIComponent(q)}`)
        .then(r => r.json())
        .then(data => {
            if (data.results.length > 0) {
                state.currentStocks = data.results.map(s => ({
                    '代码': s.code, '名称': s.name, '行业': s.industry,
                    '现价': s.price, '涨跌%': s.change_pct,
                    '命中策略数': s.hits, '综合评分': s.score,
                }));
                document.getElementById('panelTitle').textContent = `搜索结果: "${q}"`;
                document.getElementById('panelDesc').textContent = `找到 ${data.results.length} 只匹配股票`;
                document.getElementById('panelCount').textContent = `${data.results.length} 只`;

                // 清空策略高亮
                document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));
                state.currentView = { type: 'search' };

                const tbody = document.getElementById('tableBody');
                tbody.innerHTML = state.currentStocks.map(s => {
                    const chg = s['涨跌%'];
                    const chgClass = chg > 0 ? 'text-up' : chg < 0 ? 'text-down' : 'text-flat';
                    const chgText = chg != null ? (chg > 0 ? '+' : '') + chg.toFixed(2) + '%' : '-';
                    return `<tr class="hover:bg-blue-50" onclick="showDetail('${s['代码']}')">
                        <td class="px-4 py-2.5 font-mono text-blue-600 font-medium">${s['代码']}</td>
                        <td class="px-4 py-2.5 font-medium">${s['名称']}</td>
                        <td class="px-4 py-2.5 text-gray-500 text-xs">${s['行业'] || '-'}</td>
                        <td class="px-4 py-2.5 text-right font-mono">${s['现价']?.toFixed(2) || '-'}</td>
                        <td class="px-4 py-2.5 text-right font-mono font-medium ${chgClass}">${chgText}</td>
                        <td class="px-4 py-2.5 text-center">${s['命中策略数']}</td>
                        <td class="px-4 py-2.5 text-right font-bold text-orange-600">${s['综合评分']}</td>
                    </tr>`;
                }).join('');

                // 更新表头
                document.getElementById('tableHead').innerHTML = `<tr>
                    <th class="px-4 py-3 text-left font-medium text-gray-600">代码</th>
                    <th class="px-4 py-3 text-left font-medium text-gray-600">名称</th>
                    <th class="px-4 py-3 text-left font-medium text-gray-600">行业</th>
                    <th class="px-4 py-3 text-right font-medium text-gray-600">现价</th>
                    <th class="px-4 py-3 text-right font-medium text-gray-600">涨跌%</th>
                    <th class="px-4 py-3 text-center font-medium text-gray-600">命中数</th>
                    <th class="px-4 py-3 text-right font-medium text-gray-600">评分</th>
                </tr>`;

                document.getElementById('stockTable').classList.remove('hidden');
                document.getElementById('emptyState').classList.add('hidden');
            }
        });
}

// ── 股票详情 ──
function showDetail(code) {
    fetch(`/api/stock/${code}`)
        .then(r => r.json())
        .then(data => {
            if (data.error) return;
            const modal = document.getElementById('detailModal');
            const content = document.getElementById('detailContent');

            const strategiesHtml = (data.strategies_hit || []).map(s => {
                const sr = state.strategies.find(st => st.id === s);
                const color = sr ? state.catColors[sr.category] : '#666';
                return `<span class="detail-tag" style="background:${color}20;color:${color};border:1px solid ${color}40">${s} ${sr?.name || ''}</span>`;
            }).join('');

            const fmt = (v, suffix) => v != null ? (typeof v === 'number' ? v.toFixed(2) : v) + (suffix || '') : '-';

            content.innerHTML = `
                <div class="flex items-center justify-between mb-4">
                    <div>
                        <h3 class="text-2xl font-bold">${data.name}</h3>
                        <p class="text-gray-500 text-sm">${data.code} | ${data.industry}</p>
                    </div>
                    <div class="text-right">
                        <div class="text-2xl font-bold">${fmt(data.price)}</div>
                        <div class="${(data.change_pct || 0) >= 0 ? 'text-up' : 'text-down'} font-bold">
                            ${(data.change_pct || 0) >= 0 ? '+' : ''}${fmt(data.change_pct, '%')}
                        </div>
                    </div>
                </div>

                <div class="flex items-center gap-2 mb-4">
                    <span class="bg-orange-100 text-orange-700 px-3 py-1 rounded-full text-sm font-bold">综合评分: ${data.score}</span>
                    <span class="bg-blue-100 text-blue-700 px-3 py-1 rounded-full text-sm">命中 ${data.strategies_hit.length} 个策略</span>
                </div>

                ${data.strategies_hit.length ? `<div class="mb-4"><p class="text-xs text-gray-500 mb-1">命中策略:</p>${strategiesHtml}</div>` : ''}

                <h4 class="font-semibold text-gray-700 mb-2 mt-4">技术指标</h4>
                <div class="detail-grid">
                    ${detailItem('MA5', fmt(data.ma5))}
                    ${detailItem('MA10', fmt(data.ma10))}
                    ${detailItem('MA20', fmt(data.ma20))}
                    ${detailItem('MA60', fmt(data.ma60))}
                    ${detailItem('RSI(14)', fmt(data.rsi14))}
                    ${detailItem('BIAS(20)', fmt(data.bias20, '%'))}
                    ${detailItem('DIF', fmt(data.dif))}
                    ${detailItem('DEA', fmt(data.dea))}
                    ${detailItem('MACD柱', fmt(data.macd_hist))}
                    ${detailItem('布林上轨', fmt(data.boll_upper))}
                    ${detailItem('布林中轨', fmt(data.boll_mid))}
                    ${detailItem('布林下轨', fmt(data.boll_lower))}
                    ${detailItem('60日动量', fmt(data.momentum_60d, '%'))}
                    ${detailItem('60日波动率', fmt(data.volatility_60d, '%'))}
                </div>

                <h4 class="font-semibold text-gray-700 mb-2 mt-4">基本面</h4>
                <div class="detail-grid">
                    ${detailItem('PE', fmt(data.pe))}
                    ${detailItem('PB', fmt(data.pb))}
                    ${detailItem('ROE', fmt(data.roe, '%'))}
                    ${detailItem('毛利率', fmt(data.gm, '%'))}
                    ${detailItem('净利润(亿)', fmt(data.ni))}
                    ${detailItem('利润增速', fmt(data.np_yoy, '%'))}
                    ${detailItem('EPS', fmt(data.eps))}
                    ${detailItem('BPS', fmt(data.bps))}
                </div>

                <button onclick="closeDetail()" class="mt-6 w-full bg-gray-100 hover:bg-gray-200 text-gray-600 py-2 rounded-lg transition">关闭</button>
            `;

            modal.classList.remove('hidden');
            modal.classList.add('flex');
        });
}

function detailItem(label, value) {
    return `<div class="detail-item"><span class="label">${label}</span><span class="value">${value}</span></div>`;
}

function closeDetail(e) {
    if (e && e.target !== e.currentTarget) return;
    const modal = document.getElementById('detailModal');
    modal.classList.add('hidden');
    modal.classList.remove('flex');
}

// ── 操作按钮 ──
function rescan() {
    if (confirm('确定重新扫描? 这可能需要30秒左右。')) {
        fetch('/api/rescan')
            .then(r => r.json())
            .then(() => {
                document.getElementById('mainContent').classList.add('hidden');
                document.getElementById('loadingScreen').classList.remove('hidden');
                document.getElementById('loadingScreen').innerHTML = `
                    <div class="text-center">
                        <div class="loading-spinner mx-auto mb-4"></div>
                        <p class="text-gray-500 text-lg">正在重新扫描...</p>
                    </div>`;
                setTimeout(pollStatus, 3000);
            });
    }
}

let updateTimer = null;

function startUpdate() {
    if (updateTimer) return;
    if (!confirm('确定更新行情数据?\n\n这会从 baostock 拉取最新K线数据，通常需要10-30分钟。\n更新完成后会自动重新扫描策略。')) return;

    fetch('/api/update')
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                alert(data.error);
                return;
            }
            // 显示进度条
            document.getElementById('updateBar').classList.remove('hidden');
            document.getElementById('btnUpdate').textContent = '⬆ 更新中...';
            document.getElementById('btnUpdate').classList.remove('bg-amber-500', 'hover:bg-amber-600');
            document.getElementById('btnUpdate').classList.add('bg-gray-400', 'cursor-not-allowed');
            // 开始轮询进度
            updateTimer = setInterval(pollUpdateStatus, 2000);
        });
}

function pollUpdateStatus() {
    fetch('/api/update_status')
        .then(r => r.json())
        .then(data => {
            const bar = document.getElementById('updateBar');
            const msg = document.getElementById('updateMsg');
            const pct = document.getElementById('updatePct');
            const progress = document.getElementById('updateProgress');
            const logEl = document.getElementById('updateLog');

            msg.textContent = data.message || '正在更新...';
            pct.textContent = data.progress + '%';
            progress.style.width = data.progress + '%';

            if (data.log && data.log.length) {
                logEl.innerHTML = data.log.slice(-5).map(l => `<div>${l}</div>`).join('');
                logEl.scrollTop = logEl.scrollHeight;
            }

            if (!data.running) {
                clearInterval(updateTimer);
                updateTimer = null;

                if (data.stage === 'done') {
                    msg.textContent = '✅ ' + (data.log?.slice(-1)[0] || '更新完成!');
                    progress.style.width = '100%';
                    pct.textContent = '100%';
                    bar.classList.remove('bg-amber-50', 'border-amber-200');
                    bar.classList.add('bg-green-50', 'border-green-200');
                } else if (data.stage === 'error') {
                    msg.textContent = '❌ ' + data.message;
                    bar.classList.remove('bg-amber-50', 'border-amber-200');
                    bar.classList.add('bg-red-50', 'border-red-200');
                }

                // 恢复按钮
                const btn = document.getElementById('btnUpdate');
                btn.textContent = '⬆ 更新行情';
                btn.classList.remove('bg-gray-400', 'cursor-not-allowed');
                btn.classList.add('bg-amber-500', 'hover:bg-amber-600');

                // 5秒后隐藏进度条
                setTimeout(() => bar.classList.add('hidden'), 8000);
            }
        });
}

function exportExcel() {
    fetch('/api/export')
        .then(r => {
            if (!r.ok) throw new Error('导出失败');
            return r.blob();
        })
        .then(blob => {
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = `多策略选股报告.xlsx`;
            a.click();
            URL.revokeObjectURL(url);
        })
        .catch(err => alert('导出失败: ' + err.message));
}

// ── 工具函数 ──
function debounce(fn, delay) {
    let timer;
    return function (...args) {
        clearTimeout(timer);
        timer = setTimeout(() => fn.apply(this, args), delay);
    };
}

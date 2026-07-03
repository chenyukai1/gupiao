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
        'D-基本面': '#BF8F00', 'E-多因子': '#C00000', 'F-个人': '#E91E63',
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
        '#11': ['毛利率%', '经营现金流', '净利增速%', '营收增速%'],
        '#12': ['60日涨幅%', '量比', '偏离MA60%', '排名'],
        '#13': ['60日波动率%', '排名'],
        '#P4': ['score', '60日涨幅%', '净利增速%', '风险扣分'],
        'p4streak': ['上榜次数', '连续在榜', '最新score'],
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

    // P4 专属: 显示"上榜统计"窗口按钮组
    const p4bar = document.getElementById('p4StreakBar');
    if (id === '#P4') {
        p4bar.classList.remove('hidden');
        p4bar.classList.add('flex');
        highlightP4Day(0);
    } else {
        p4bar.classList.add('hidden');
        p4bar.classList.remove('flex');
    }

    fetch(`/api/strategy/${encodeURIComponent(id)}`)
        .then(r => r.json())
        .then(data => {
            state.currentStocks = data.stocks;
            buildTable(id, data.stocks);
        });
}

// ── P4 上榜统计 (5/10/30/100天窗口) ──
function hideP4StreakBar() {
    const p4bar = document.getElementById('p4StreakBar');
    if (p4bar) { p4bar.classList.add('hidden'); p4bar.classList.remove('flex'); }
}

function highlightP4Day(days) {
    document.querySelectorAll('.p4-day-btn').forEach(b => {
        const on = parseInt(b.dataset.days) === days;
        b.classList.toggle('bg-pink-100', on);
        b.classList.toggle('text-pink-700', on);
        b.classList.toggle('bg-gray-100', !on);
    });
}

function showP4Streak(days) {
    highlightP4Day(days);
    // days=0 表示回到"当日候选"视图
    if (days === 0) {
        selectStrategyPanelOnly();
        state.currentView = { type: 'strategy', id: '#P4' };
        fetch(`/api/strategy/${encodeURIComponent('#P4')}`)
            .then(r => r.json())
            .then(data => {
                state.currentStocks = data.stocks;
                document.getElementById('panelDesc').textContent = '当日 P4 候选 (综合分排序)';
                document.getElementById('panelCount').textContent = `${data.count} 只`;
                buildTable('#P4', data.stocks);
            });
        return;
    }

    state.currentView = { type: 'p4streak', days };
    state.sortCol = '';
    state.sortDir = 'desc';
    document.getElementById('panelTitle').textContent = `#P4 均衡三因子 · ${days}日上榜统计`;
    document.getElementById('panelDesc').textContent = `最近${days}个交易日内, 每只股票进入 P4 前10 的次数与连续天数`;
    document.getElementById('tableFilter').value = '';
    document.getElementById('panelCount').textContent = '统计中...';

    const poll = () => {
        fetch(`/api/p4_streak?days=${days}`)
            .then(r => r.json())
            .then(data => {
                if (data.status === 'loading') {
                    document.getElementById('panelCount').textContent = '后台统计计算中...';
                    document.getElementById('emptyState').classList.remove('hidden');
                    document.getElementById('emptyState').querySelector('p').textContent = 'P4历史上榜统计计算中 (约1-2分钟), 请稍候…';
                    document.getElementById('stockTable').classList.add('hidden');
                    setTimeout(() => { if (state.currentView.type === 'p4streak' && state.currentView.days === days) poll(); }, 4000);
                    return;
                }
                if (state.currentView.type !== 'p4streak' || state.currentView.days !== days) return;
                state.currentStocks = data.stocks;
                document.getElementById('panelDesc').textContent =
                    `${data.window_start} ~ ${data.window_end} 共${data.days}个交易日, 进入过 P4 前10 的股票`;
                document.getElementById('panelCount').textContent = `${data.count} 只`;
                buildTable('p4streak', data.stocks);
            });
    };
    poll();
}

function selectStrategyPanelOnly() {
    document.getElementById('panelTitle').textContent = '#P4 均衡三因子';
}

// ── 多策略交叉 ──
function showCross(min) {
    min = min || 3;
    document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));
    hideP4StreakBar();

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

// ── 计算某视图的完整列集 (buildTable 和 renderTableBody 共用) ──
function columnsFor(viewId) {
    if (viewId === 'cross') {
        return ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '综合评分', '命中策略'];
    }
    if (viewId === 'p4streak') {
        return ['代码', '名称', '行业', '现价', '涨跌%', '上榜次数', '连续在榜', '最新score'];
    }
    const baseCols = ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '评分', 'PE', 'PB', 'ROE%', '净利润(亿)'];
    const extraCols = state.strategyColumns[viewId] || [];
    return [...baseCols, ...extraCols];
}

// ── 构建表格 ──
function buildTable(viewId, stocks) {
    const allCols = columnsFor(viewId);

    // 渲染表头
    const thead = document.getElementById('tableHead');
    thead.innerHTML = '<tr>' + allCols.map(col => {
        const isNum = !['代码', '名称', '行业', '命中策略'].includes(col);
        const align = isNum ? 'text-right' : 'text-left';
        return `<th class="px-3 py-3 ${align} font-medium text-gray-600 cursor-pointer hover:text-gray-900 whitespace-nowrap" data-sort="${col}">${col} <span class="sort-arrow">↕</span></th>`;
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

        // 构建当前视图的所有列 (与 buildTable 一致)
        const viewId = state.currentView?.type === 'cross' ? 'cross'
                     : state.currentView?.type === 'p4streak' ? 'p4streak'
                     : state.currentView?.type === 'strategy' ? state.currentView.id : null;
        const allCols = columnsFor(viewId);
        // 基础5列已在前4个td里, 其余动态生成
        const restCols = allCols.slice(5);

        let extraHtml = '';
        restCols.forEach(col => {
            const v = s[col];
            if (col === '命中数' || col === '综合评分') {
                const hitN = v || 0;
                if (col === '命中数') {
                    const hitClass = hitN >= 5 ? 'hit-5' : hitN >= 4 ? 'hit-4' : hitN >= 3 ? 'hit-3' : hitN >= 2 ? 'hit-2' : 'hit-1';
                    extraHtml += `<td class="px-3 py-2.5 text-center"><span class="hit-badge ${hitClass}">${hitN}</span></td>`;
                } else {
                    extraHtml += `<td class="px-3 py-2.5 text-right font-bold text-orange-600">${hitN}</td>`;
                }
            } else if (col === '评分') {
                extraHtml += `<td class="px-3 py-2.5 text-right font-bold text-orange-600">${v || 0}</td>`;
            } else if (col === '上榜次数' || col === '连续在榜') {
                // 上榜/连续: 数值越大越醒目 (粉色徽标)
                const n = v || 0;
                extraHtml += `<td class="px-3 py-2.5 text-center"><span class="inline-block min-w-[28px] px-2 py-0.5 rounded-full font-bold ${n>0?'bg-pink-100 text-pink-700':'text-gray-400'}">${n}</span></td>`;
            } else if (col === '命中策略') {
                extraHtml += `<td class="px-3 py-2.5 text-xs text-gray-500 max-w-[200px] truncate" title="${v || ''}">${v || ''}</td>`;
            } else if (v == null) {
                extraHtml += `<td class="px-3 py-2.5 text-right text-gray-400">-</td>`;
            } else if (typeof v === 'number') {
                extraHtml += `<td class="px-3 py-2.5 text-right font-mono">${v.toFixed(2)}</td>`;
            } else {
                extraHtml += `<td class="px-3 py-2.5 text-right">${v}</td>`;
            }
        });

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
                    <button onclick="toggleFavorite('${data.code}', '${data.name}')" id="btnFav" class="ml-auto px-3 py-1 rounded-full text-sm font-medium transition cursor-pointer ${isFavorite(data.code) ? 'bg-amber-500 text-white' : 'bg-gray-100 text-gray-600 hover:bg-amber-100'}">
                        ${isFavorite(data.code) ? '⭐ 已加自选' : '☆ 加入自选'}
                    </button>
                </div>

                ${data.strategies_hit.length ? `<div class="mb-4"><p class="text-xs text-gray-500 mb-1">命中策略:</p>${strategiesHtml}</div>` : ''}

                <h4 class="font-semibold text-gray-700 mb-2 mt-4">K线走势 (近120日)</h4>
                <div class="kline-wrap mb-4">
                    <div id="klineChart"></div>
                </div>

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

            // 渲染交互式 K 线图 (弹窗显示后, 容器才有尺寸)
            renderKline(code);
        });
}

// ── K 线图 (Lightweight Charts) ──
let _klineChartInstance = null;

function renderKline(code) {
    // 销毁上一个图表实例, 避免重复创建泄漏
    if (_klineChartInstance) {
        try { _klineChartInstance.remove(); } catch (e) {}
        _klineChartInstance = null;
    }
    const container = document.getElementById('klineChart');
    if (!container) return;
    if (typeof LightweightCharts === 'undefined') {
        container.innerHTML = '<div class="text-center text-red-400 py-8 text-sm">图表库加载失败,请检查网络后刷新</div>';
        console.error('LightweightCharts 未定义, CDN 可能加载失败');
        return;
    }

    // 临时占位, 提示加载中
    container.innerHTML = '<div class="text-center text-gray-400 py-8 text-sm">加载K线数据...</div>';

    fetch(`/api/kline/${code}`)
        .then(r => r.json())
        .then(data => {
            const c = document.getElementById('klineChart');
            if (!c) return;
            if (!data.kline || !data.kline.length) {
                c.innerHTML = '<div class="text-center text-gray-400 py-8 text-sm">暂无K线数据</div>';
                return;
            }
            c.innerHTML = '';

            const chart = LightweightCharts.createChart(c, {
                width: c.clientWidth,
                height: 300,
                layout: {
                    background: { type: 'solid', color: '#ffffff' },
                    textColor: '#333',
                    fontSize: 11,
                },
                grid: {
                    vertLines: { color: '#f0f0f0' },
                    horzLines: { color: '#f0f0f0' },
                },
                rightPriceScale: { borderColor: '#ddd' },
                timeScale: {
                    borderColor: '#ddd',
                    timeVisible: false,
                },
                crosshair: { mode: 0 },
            });
            _klineChartInstance = chart;

            // 蜡烛图主图 (A股习惯: 红涨绿跌)
            const candleSeries = chart.addCandlestickSeries({
                upColor: '#ef5350', downColor: '#26a69a',
                borderUpColor: '#ef5350', borderDownColor: '#26a69a',
                wickUpColor: '#ef5350', wickDownColor: '#26a69a',
            });
            candleSeries.setData(data.kline);

            // 叠加均线 (MA5/MA10/MA20/MA60)
            const maColors = { ma5: '#f59e0b', ma10: '#3b82f6', ma20: '#a855f7', ma60: '#6b7280' };
            const maNames = { ma5: 'MA5', ma10: 'MA10', ma20: 'MA20', ma60: 'MA60' };
            ['ma5', 'ma10', 'ma20', 'ma60'].forEach(key => {
                if (data[key] && data[key].length) {
                    const line = chart.addLineSeries({
                        color: maColors[key], lineWidth: 1, priceLineVisible: false,
                        lastValueVisible: false, crosshairMarkerVisible: false,
                    });
                    line.setData(data[key]);
                }
            });

            // 叠加布林带 (上下轨虚线 + 中轨)
            if (data.boll_upper && data.boll_upper.length) {
                const bollU = chart.addLineSeries({
                    color: 'rgba(107,114,128,0.5)', lineWidth: 1, lineStyle: 2,
                    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
                });
                bollU.setData(data.boll_upper);
                const bollL = chart.addLineSeries({
                    color: 'rgba(107,114,128,0.5)', lineWidth: 1, lineStyle: 2,
                    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
                });
                bollL.setData(data.boll_lower);
                const bollM = chart.addLineSeries({
                    color: 'rgba(107,114,128,0.3)', lineWidth: 1, lineStyle: 1,
                    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
                });
                bollM.setData(data.boll_mid);
            }

            // 成交量副图 (直方图, 独立刻度, 压到底部20%)
            const volumeSeries = chart.addHistogramSeries({
                priceFormat: { type: 'volume' },
                priceScaleId: '',   // overlay 空字符串=独立刻度
            });
            volumeSeries.priceScale().applyOptions({
                scaleMargins: { top: 0.8, bottom: 0 },
            });
            const volData = (data.volume || []).map(v => ({
                time: v.time,
                value: v.value,
                color: v.up ? 'rgba(239,83,80,0.5)' : 'rgba(38,166,154,0.5)',
            }));
            volumeSeries.setData(volData);

            chart.timeScale().fitContent();

            // 自适应宽度
            const resize = () => {
                if (_klineChartInstance && c.clientWidth > 0) {
                    _klineChartInstance.applyOptions({ width: c.clientWidth });
                }
            };
            window.addEventListener('resize', resize);
        })
        .catch(err => {
            const c = document.getElementById('klineChart');
            if (c) c.innerHTML = '<div class="text-center text-red-400 py-8 text-sm">K线加载失败: ' + (err && err.message ? err.message : err) + '</div>';
            console.error('kline error', err);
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
    // 销毁 K 线图实例, 避免泄漏
    if (_klineChartInstance) {
        try { _klineChartInstance.remove(); } catch (e) {}
        _klineChartInstance = null;
    }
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

// ── 自选股 (localStorage) ──
const FAV_KEY = 'gupiao_favorites';

function getFavorites() {
    try { return JSON.parse(localStorage.getItem(FAV_KEY) || '[]'); }
    catch (e) { return []; }
}

function saveFavorites(favs) {
    localStorage.setItem(FAV_KEY, JSON.stringify(favs));
    updateFavCount();
}

function isFavorite(code) {
    return getFavorites().some(f => f.code === code);
}

function toggleFavorite(code, name) {
    const favs = getFavorites();
    const idx = favs.findIndex(f => f.code === code);
    if (idx >= 0) {
        favs.splice(idx, 1);
    } else {
        favs.push({ code, name, time: new Date().toLocaleString() });
    }
    saveFavorites(favs);
    // 更新弹窗按钮状态
    const btn = document.getElementById('btnFav');
    if (btn) {
        const fav = isFavorite(code);
        btn.textContent = fav ? '⭐ 已加自选' : '☆ 加入自选';
        btn.className = fav
            ? 'ml-auto px-3 py-1 rounded-full text-sm font-medium transition cursor-pointer bg-amber-500 text-white'
            : 'ml-auto px-3 py-1 rounded-full text-sm font-medium transition cursor-pointer bg-gray-100 text-gray-600 hover:bg-amber-100';
    }
}

function updateFavCount() {
    const el = document.getElementById('favCount');
    if (el) el.textContent = getFavorites().length;
}

function showFavorites() {
    const favs = getFavorites();
    if (!favs.length) {
        alert('还没有自选股,点击股票详情里的"加入自选"添加');
        return;
    }

    state.currentView = { type: 'favorites', id: 'favorites' };
    hideP4StreakBar();
    document.getElementById('panelTitle').textContent = `⭐ 我的自选 (${favs.length})`;
    document.getElementById('panelDesc').textContent = '点击行查看详情';
    document.getElementById('tableFilter').value = '';

    // 调后端批量取数据
    fetch('/api/favorites', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ codes: favs.map(f => f.code) }),
    })
        .then(r => r.json())
        .then(data => {
            state.currentStocks = data.stocks;
            document.getElementById('panelCount').textContent = `${data.count} 只`;

            // 自选用基础列 + 命中数 + 评分
            const cols = ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '评分', 'PE', 'ROE%'];
            const thead = document.getElementById('tableHead');
            thead.innerHTML = '<tr>' + cols.map(col => {
                const isNum = !['代码', '名称', '行业'].includes(col);
                const align = isNum ? 'text-right' : 'text-left';
                return `<th class="px-3 py-3 ${align} font-medium text-gray-600 cursor-pointer hover:text-gray-900 whitespace-nowrap" data-sort="${col}">${col} <span class="sort-arrow">↕</span></th>`;
            }).join('') + '</tr>';

            // 渲染: 复用 renderTableBody, 但它依赖 strategyColumns, 这里手动渲染
            const tbody = document.getElementById('tableBody');
            if (!data.stocks.length) {
                tbody.innerHTML = `<tr><td colspan="20" class="text-center py-8 text-gray-400">暂无数据</td></tr>`;
                return;
            }
            tbody.innerHTML = data.stocks.map(s => {
                const chg = s['涨跌%'];
                const chgClass = chg > 0 ? 'text-up' : chg < 0 ? 'text-down' : 'text-flat';
                const chgText = chg != null ? (chg > 0 ? '+' : '') + chg.toFixed(2) + '%' : '-';
                const price = s['现价'] != null ? s['现价'].toFixed(2) : '-';
                const hitN = s['命中数'] || 0;
                const hitClass = hitN >= 5 ? 'hit-5' : hitN >= 4 ? 'hit-4' : hitN >= 3 ? 'hit-3' : hitN >= 2 ? 'hit-2' : 'hit-1';
                const fmtV = v => v == null ? '-' : (typeof v === 'number' ? v.toFixed(2) : v);
                return `<tr class="hover:bg-blue-50" onclick="showDetail('${s['代码']}')">
                    <td class="px-4 py-2.5 font-mono text-blue-600 font-medium">${s['代码']}</td>
                    <td class="px-4 py-2.5 font-medium">${s['名称']}</td>
                    <td class="px-4 py-2.5 text-gray-500 text-xs">${s['行业'] || '-'}</td>
                    <td class="px-4 py-2.5 text-right font-mono">${price}</td>
                    <td class="px-4 py-2.5 text-right font-mono font-medium ${chgClass}">${chgText}</td>
                    <td class="px-3 py-2.5 text-center"><span class="hit-badge ${hitClass}">${hitN}</span></td>
                    <td class="px-3 py-2.5 text-right font-bold text-orange-600">${s['评分'] || 0}</td>
                    <td class="px-3 py-2.5 text-right font-mono">${fmtV(s['PE'])}</td>
                    <td class="px-3 py-2.5 text-right font-mono">${fmtV(s['ROE%'])}</td>
                </tr>`;
            }).join('');
            document.getElementById('stockTable').classList.remove('hidden');
            document.getElementById('emptyState').classList.add('hidden');
        });
}

// 页面加载时刷新自选计数
document.addEventListener('DOMContentLoaded', () => {
    updateFavCount();
});

// ── 回测 (vectorbt) ──
let _btChartInstance = null;
let _btPollTimer = null;

function openBacktestModal() {
    const modal = document.getElementById('backtestModal');
    modal.classList.remove('hidden');
    modal.classList.add('flex');
}

function closeBacktest(e) {
    if (e && e.target !== e.currentTarget) return;
    const modal = document.getElementById('backtestModal');
    modal.classList.add('hidden');
    modal.classList.remove('flex');
    // 停止轮询 + 销毁图表
    if (_btPollTimer) { clearInterval(_btPollTimer); _btPollTimer = null; }
    if (_btChartInstance) { try { _btChartInstance.remove(); } catch(e){} _btChartInstance = null; }
}

function startBacktest() {
    const start = document.getElementById('btStart').value;
    const end = document.getElementById('btEnd').value;
    const capital = parseInt(document.getElementById('btCapital').value);
    const maxPos = parseInt(document.getElementById('btMaxPos').value);

    if (!start || !end) { alert('请选择起止日期'); return; }

    // 显示进度, 隐藏旧结果
    document.getElementById('btProgress').classList.remove('hidden');
    document.getElementById('btResult').classList.add('hidden');
    document.getElementById('btnRunBacktest').disabled = true;
    document.getElementById('btnRunBacktest').textContent = '回测中...';
    document.getElementById('btBar').style.width = '0%';
    document.getElementById('btPct').textContent = '0%';
    document.getElementById('btMsg').textContent = '提交中...';

    fetch('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ start, end, capital, max_pos: maxPos }),
    })
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                alert(data.error);
                resetBtButton();
                return;
            }
            // 轮询进度
            _btPollTimer = setInterval(pollBacktest, 1500);
        })
        .catch(err => { alert('启动失败: ' + err); resetBtButton(); });
}

function pollBacktest() {
    fetch('/api/backtest_status')
        .then(r => r.json())
        .then(d => {
            document.getElementById('btBar').style.width = d.progress + '%';
            document.getElementById('btPct').textContent = d.progress + '%';
            document.getElementById('btMsg').textContent = d.message || d.phase;

            if (d.error) {
                clearInterval(_btPollTimer); _btPollTimer = null;
                document.getElementById('btMsg').textContent = '错误: ' + d.error;
                resetBtButton();
                return;
            }
            if (!d.running && d.has_result) {
                clearInterval(_btPollTimer); _btPollTimer = null;
                resetBtButton();
                loadBacktestResult();
            }
        });
}

function resetBtButton() {
    const btn = document.getElementById('btnRunBacktest');
    btn.disabled = false;
    btn.textContent = '开始回测';
}

function loadBacktestResult() {
    fetch('/api/backtest_result')
        .then(r => r.json())
        .then(data => {
            if (data.error) return;
            document.getElementById('btProgress').classList.add('hidden');
            document.getElementById('btResult').classList.remove('hidden');
            document.getElementById('btSummary').textContent =
                `${data.start} ~ ${data.end} | 资金 ${(data.capital/10000).toFixed(0)}万 | 耗时 ${data.elapsed}s`;

            // 渲染指标表
            const cols = ['#', '策略', '类别', '总收益%', '夏普', 'Sortino', '最大回撤%', 'Calmar', '胜率%', '盈亏比', '交易数'];
            document.getElementById('btTableHead').innerHTML =
                '<tr>' + cols.map(c => `<th class="px-2 py-2 text-right font-medium text-gray-600 whitespace-nowrap">${c}</th>`).join('') + '</tr>';

            const tbody = document.getElementById('btTableBody');
            tbody.innerHTML = data.strategies.map(s => {
                const retClass = s.total_return > 0 ? 'text-up' : s.total_return < 0 ? 'text-down' : '';
                return `<tr class="hover:bg-purple-50">
                    <td class="px-2 py-2 text-right font-mono text-purple-600">#${s.id}</td>
                    <td class="px-2 py-2 text-right">${s.name}</td>
                    <td class="px-2 py-2 text-right text-gray-500">${s.category}</td>
                    <td class="px-2 py-2 text-right font-bold ${retClass}">${s.total_return > 0 ? '+' : ''}${s.total_return}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.sharpe}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.sortino}</td>
                    <td class="px-2 py-2 text-right font-mono text-down">${s.max_drawdown}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.calmar}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.win_rate}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.profit_loss_ratio}</td>
                    <td class="px-2 py-2 text-right font-mono">${s.trades}</td>
                </tr>`;
            }).join('');

            // 渲染净值曲线 (Lightweight Charts)
            renderBtChart(data);
        });
}

function renderBtChart(data) {
    if (_btChartInstance) { try { _btChartInstance.remove(); } catch(e){} _btChartInstance = null; }
    const container = document.getElementById('btChart');
    if (!container || typeof LightweightCharts === 'undefined') return;
    container.innerHTML = '';

    const chart = LightweightCharts.createChart(container, {
        width: container.clientWidth,
        height: 360,
        layout: { background: { type: 'solid', color: '#ffffff' }, textColor: '#333', fontSize: 11 },
        grid: { vertLines: { color: '#f0f0f0' }, horzLines: { color: '#f0f0f0' } },
        rightPriceScale: { borderColor: '#ddd' },
        timeScale: { borderColor: '#ddd', timeVisible: false },
        crosshair: { mode: 0 },
    });
    _btChartInstance = chart;

    const colors = ['#1f77b4','#ff7f0e','#2ca02c','#d62728','#9467bd','#8c564b',
                    '#e377c2','#7f7f7f','#bcbd22','#17becf','#aec7e8','#ffbb78','#98df8a'];
    data.strategies.forEach((s, i) => {
        if (!s.nav || !s.nav.length) return;
        const lineData = s.dates.map((d, idx) => ({ time: d, value: s.nav[idx] }));
        const line = chart.addLineSeries({
            color: colors[i % colors.length], lineWidth: 1.5,
            priceLineVisible: false, lastValueVisible: false,
        });
        line.setData(lineData);
    });
    chart.timeScale().fitContent();

    const resize = () => {
        if (_btChartInstance && container.clientWidth > 0) {
            _btChartInstance.applyOptions({ width: container.clientWidth });
        }
    };
    window.addEventListener('resize', resize);
}

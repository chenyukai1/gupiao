/**
 * A股多策略选股系统 - 前端交互逻辑
 */

// login_required intercept: API 401 时跳转登录页
(function () {
    const nativeFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
        return nativeFetch(input, init).then((response) => {
            try {
                const url = typeof input === 'string' ? input : (input && input.url) || '';
                if (response.status === 401 && String(url).startsWith('/api/')) {
                    const next = encodeURIComponent(window.location.pathname + window.location.search);
                    window.location.href = `/login?next=${next}`;
                }
            } catch (e) { /* ignore */ }
            return response;
        });
    };
})();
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
        'H-题材': '#FF5722',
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
        '#P4': ['score', '60日涨幅', '净利增速', '质量分', '成长分', '动量分', '相对强度分', '估值分', '风险扣分', '偏离MA60%'],
        '#P5': ['排名', 'score', '60日涨幅', '买点', '买点说明', '一手需', '止损参考', '止盈规则'],
        '#MR': ['排名', 'score', '20日涨幅', '60日涨幅', '近5日涨幅', '目标持仓', '止损规则'],
        '#TH1': ['行业日涨%', '量比', 'score', '理由'],
        '#TH2': ['近5日涨%', '行业5日%', '行业涨停数', 'score', '理由'],
        '#TH3': ['量比', '人气加分', 'score', '理由'],
        '#TH4': ['行业日涨%', '板块内排名', 'score', '理由'],
        '#TH5': ['行业5日%', '60日涨幅', 'score', '理由'],
        '#TH6': ['近5日涨%', '行业加速度', '量比', 'score', '理由'],
        '#TH7': ['量比', 'MA5偏离%', 'score', '理由'],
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
                const headerDateMobile = document.getElementById('headerDateMobile');
                if (headerDateMobile) headerDateMobile.textContent = `数据截止: ${data.max_date}`;
                document.getElementById('headerStats').textContent =
                    `${data.stats.total_stocks} 只股票 | 耗时 ${data.stats.elapsed}s`;
                const headerStatsMobile = document.getElementById('headerStatsMobile');
                if (headerStatsMobile) headerStatsMobile.textContent =
                    `${data.stats.total_stocks} 只 | ${data.stats.elapsed}s`;
                const btEnd = document.getElementById('btEnd');
                if (btEnd && data.max_date) btEnd.value = data.max_date;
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
    closeSidebar();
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
    document.getElementById('panelTitle').textContent = `#P4 进攻成长动量 · ${days}日上榜统计`;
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
    document.getElementById('panelTitle').textContent = '#P4 进攻成长动量';
}

// ── 多策略交叉 ──
function showCross(min) {
    closeSidebar();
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
    if (viewId === 'search') {
        return ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '评分'];
    }
    if (viewId === 'favorites') {
        return ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '评分', 'PE', 'ROE%'];
    }
    const baseCols = ['代码', '名称', '行业', '现价', '涨跌%', '命中数', '评分', 'PE', 'PB', 'ROE%', '净利润(亿)'];
    const extraCols = state.strategyColumns[viewId] || [];
    return [...baseCols, ...extraCols];
}

// ── 构建表格 ──
function buildTable(viewId, stocks) {
    const allCols = columnsFor(viewId);

    // 渲染表头 (首列为序号, 不参与排序)
    const thead = document.getElementById('tableHead');
    thead.innerHTML = '<tr><th class="px-3 py-3 text-right font-medium text-gray-400 w-10">#</th>' + allCols.map(col => {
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
        tbody.innerHTML = `<tr><td colspan="24" class="text-center py-8 text-gray-400">暂无数据</td></tr>`;
        return;
    }

    tbody.innerHTML = stocks.map((s, i) => {
        const chg = s['涨跌%'];
        const chgClass = chg > 0 ? 'text-up' : chg < 0 ? 'text-down' : 'text-flat';
        const chgText = chg != null ? (chg > 0 ? '+' : '') + chg.toFixed(2) + '%' : '-';
        const price = s['现价'] != null ? s['现价'].toFixed(2) : '-';

        // 构建当前视图的所有列 (与 buildTable 一致)
        const t = state.currentView?.type;
        const viewId = t === 'strategy' ? state.currentView.id
                     : (t === 'cross' || t === 'p4streak' || t === 'search' || t === 'favorites') ? t : null;
        const allCols = columnsFor(viewId);
        // 基础5列已在前5个td里, 其余动态生成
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
            <td class="px-3 py-2.5 text-right text-gray-300 font-mono text-xs">${i + 1}</td>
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
            // 清空策略高亮, 切到搜索视图
            document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));
            hideP4StreakBar();
            state.currentView = { type: 'search' };
            state.sortCol = '';
            state.sortDir = 'desc';
            state.currentStocks = data.results.map(s => ({
                '代码': s.code, '名称': s.name, '行业': s.industry,
                '现价': s.price, '涨跌%': s.change_pct,
                '命中数': s.hits, '评分': s.score,
            }));

            document.getElementById('panelTitle').textContent = `搜索结果: "${q}"`;
            document.getElementById('panelDesc').textContent = `找到 ${data.results.length} 只匹配股票`;
            document.getElementById('panelCount').textContent = `${data.results.length} 只`;
            document.getElementById('tableFilter').value = '';

            if (!state.currentStocks.length) {
                document.getElementById('stockTable').classList.add('hidden');
                const empty = document.getElementById('emptyState');
                empty.classList.remove('hidden');
                empty.querySelector('p').textContent = `没有找到匹配 "${q}" 的股票`;
                return;
            }
            buildTable('search', state.currentStocks);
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

                <div class="mt-4">
                    <div class="flex items-center justify-between mb-2">
                        <h4 class="font-semibold text-gray-700">📰 相关新闻与AI分析</h4>
                        <button id="btnNews" onclick="loadStockNews('${data.code}')"
                            class="text-xs bg-blue-100 hover:bg-blue-200 text-blue-700 px-3 py-1 rounded-full transition font-medium">
                            🔍 搜索新闻并分析利好利空
                        </button>
                    </div>
                    <div id="newsContent" class="text-xs text-gray-400">
                        点击按钮抓取该股 + 所属行业的最新新闻, 自动分析利好利空并给出操作提示
                    </div>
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
let _klineResizeHandler = null;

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

            // 自适应宽度 (先移除上一个监听, 避免累积泄漏)
            if (_klineResizeHandler) window.removeEventListener('resize', _klineResizeHandler);
            _klineResizeHandler = () => {
                if (_klineChartInstance && c.clientWidth > 0) {
                    _klineChartInstance.applyOptions({ width: c.clientWidth });
                }
            };
            window.addEventListener('resize', _klineResizeHandler);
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

// ── 个股新闻 + AI 利好利空分析 ──
function loadStockNews(code) {
    const el = document.getElementById('newsContent');
    const btn = document.getElementById('btnNews');
    if (!el) return;
    if (btn) { btn.disabled = true; btn.textContent = '⏳ 抓取分析中 (约5-30秒)...'; }
    el.innerHTML = '<p class="text-gray-400 py-2">正在搜索个股与行业新闻, AI 分析中...</p>';

    fetch(`/api/news/${code}`)
        .then(r => r.json())
        .then(d => {
            if (btn) { btn.disabled = false; btn.textContent = '🔄 重新分析'; }
            if (d.error) { el.innerHTML = `<p class="text-red-400">${d.error}</p>`; return; }

            const hintIsNeg = /利空|预警|风险/.test(d.hint);
            const hintIsPos = /利好|买入/.test(d.hint);
            const hintCls = hintIsNeg ? 'bg-red-50 border-red-300 text-red-700'
                          : hintIsPos ? 'bg-green-50 border-green-300 text-green-700'
                          : 'bg-gray-50 border-gray-200 text-gray-600';
            const tagBadge = t => t === '利好' ? '<span class="px-1.5 py-0.5 rounded text-xs font-bold bg-red-100 text-red-600">利好</span>'
                             : t === '利空' ? '<span class="px-1.5 py-0.5 rounded text-xs font-bold bg-green-100 text-green-700">利空</span>'
                             : '<span class="px-1.5 py-0.5 rounded text-xs bg-gray-100 text-gray-500">中性</span>';

            let html = `<div class="p-2.5 border rounded-lg mb-2 ${hintCls}">
                <p class="font-bold">${d.hint}</p>
                <p class="mt-0.5 opacity-75">利好 ${d.aggregate['利好']} 条 · 利空 ${d.aggregate['利空']} 条 · 中性 ${d.aggregate['中性']} 条
                ${d.ai_enabled ? ' · 🤖 AI深度分析' : ' · 关键词规则 (配置 ai_config.json 可启用AI深度分析)'}</p>
            </div>`;

            if (!d.news.length) {
                html += '<p class="text-gray-400">暂无相关新闻</p>';
            } else {
                html += `<div class="max-h-64 overflow-auto divide-y divide-gray-50 border border-gray-100 rounded-lg">` +
                    d.news.map(n => `
                    <div class="p-2 hover:bg-gray-50">
                        <div class="flex items-center gap-1.5 flex-wrap">
                            <span class="px-1.5 py-0.5 rounded text-xs ${n.scope === '个股' ? 'bg-blue-100 text-blue-600' : 'bg-purple-100 text-purple-600'}">${n.scope}</span>
                            ${tagBadge(n.tag)}
                            <a href="${n.url}" target="_blank" class="font-medium text-gray-700 hover:text-blue-600 flex-1">${n.title}</a>
                        </div>
                        <p class="text-gray-400 mt-0.5 pl-1">${n.content}</p>
                        <p class="text-gray-300 mt-0.5 pl-1">${n.time} · ${n.source}</p>
                    </div>`).join('') + `</div>`;
            }
            el.innerHTML = html;
        })
        .catch(err => {
            if (btn) { btn.disabled = false; btn.textContent = '🔍 搜索新闻并分析利好利空'; }
            el.innerHTML = `<p class="text-red-400">新闻抓取失败: ${err}</p>`;
        });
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
    if (!confirm('确定更新行情数据?\n\n通过 TickFlow 免费服务批量拉取最新K线, 通常 1-3 分钟。\n更新完成后会自动重新扫描策略。')) return;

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
    const btn = document.getElementById('btnExport');
    if (btn && btn.disabled) return;
    if (btn) { btn.disabled = true; btn.textContent = '⬇ 生成中...'; btn.classList.add('opacity-70', 'cursor-not-allowed'); }
    const restore = () => {
        if (btn) { btn.disabled = false; btn.textContent = '⬇ 导出Excel'; btn.classList.remove('opacity-70', 'cursor-not-allowed'); }
    };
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
            restore();
        })
        .catch(err => { restore(); alert('导出失败: ' + err.message); });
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
    closeSidebar();
    const favs = getFavorites();
    if (!favs.length) {
        alert('还没有自选股,点击股票详情里的"加入自选"添加');
        return;
    }

    state.currentView = { type: 'favorites', id: 'favorites' };
    state.sortCol = '';
    state.sortDir = 'desc';
    hideP4StreakBar();
    document.querySelectorAll('.strategy-card').forEach(el => el.classList.remove('active'));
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
            buildTable('favorites', data.stocks);
        });
}

// 页面加载时刷新自选计数
document.addEventListener('DOMContentLoaded', () => {
    updateFavCount();
    const mp = document.getElementById('shadowMaxPos');
    if (mp) {
        mp.addEventListener('input', () => {
            mp.dataset.auto = '0';
        });
    }
});

// ── 我的持仓 + 今日操作单 ──

function openPositions() {
    const modal = document.getElementById('positionsModal');
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    const dateInput = document.getElementById('posDate');
    if (dateInput && !dateInput.value) {
        const md = document.getElementById('headerDate').textContent.replace('数据截止: ', '');
        dateInput.value = /^\d{4}-\d{2}-\d{2}$/.test(md) ? md : new Date().toISOString().slice(0, 10);
    }
    // 载入 P5 股票池设置
    fetch('/api/p5_settings')
        .then(r => r.json())
        .then(s => {
            const cn = document.getElementById('optExChinext');
            const st = document.getElementById('optExStar');
            if (cn) cn.checked = !!s.exclude_chinext;
            if (st) st.checked = !!s.exclude_star;
            const cap = document.getElementById('shadowCapital');
            const mp = document.getElementById('shadowMaxPos');
            if (cap) cap.value = s.shadow_capital || 1000000;
            if (mp) {
                mp.value = s.shadow_max_positions || 10;
                mp.dataset.auto = s.shadow_max_positions_auto ? '1' : '0';
            }
        });
    loadPositions();
}

function saveP5Settings() {
    const body = {
        exclude_chinext: document.getElementById('optExChinext')?.checked || false,
        exclude_star: document.getElementById('optExStar')?.checked || false,
    };
    fetch('/api/p5_settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    })
        .then(r => r.json())
        .then(() => {
            loadPositions();          // 刷新操作单买入候选
            // 如当前正看 #P5 策略页, 同步刷新
            if (state.currentView?.type === 'strategy' && state.currentView.id === '#P5') {
                selectStrategy('#P5');
            }
        });
}

function saveShadowSettings() {
    // 影子盘账户设置: 初始资金重置/回放后生效, 持仓上限对之后的调仓生效
    const capEl = document.getElementById('shadowCapital');
    const mpEl = document.getElementById('shadowMaxPos');
    const capital = parseFloat(capEl?.value) || 0;
    let maxPos = parseInt(mpEl?.value) || 0;
    if (mpEl?.dataset.auto === '1') {
        maxPos = recommendedShadowMaxPos(capital);
        mpEl.value = maxPos;
    }
    const body = {
        shadow_capital: capital,
        shadow_max_positions: maxPos,
    };
    fetch('/api/p5_settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
    });
}

function recommendedShadowMaxPos(capital) {
    const v = Number(capital) || 0;
    if (v > 0 && v <= 8000) return 2;
    if (v > 0 && v <= 15000) return 3;
    if (v > 0 && v <= 25000) return 4;
    return 10;
}

function closePositions(e) {
    if (e && e.target !== e.currentTarget) return;
    const modal = document.getElementById('positionsModal');
    modal.classList.add('hidden');
    modal.classList.remove('flex');
}

function loadPositions() {
    fetch('/api/action_plan')
        .then(r => r.json())
        .then(renderPositions)
        .catch(() => {
            document.getElementById('posContent').innerHTML =
                '<p class="text-red-400">加载失败, 请稍后重试</p>';
        });
    fetch('/api/shadow')
        .then(r => r.json())
        .then(renderShadow)
        .catch(() => {
            document.getElementById('shadowContent').innerHTML =
                '<p class="text-gray-400">影子盘数据加载失败</p>';
        });
}

function renderShadow(s) {
    const el = document.getElementById('shadowContent');
    if (!s.active) {
        el.innerHTML = `<p class="text-gray-400 text-xs">${s.message}</p>`;
        return;
    }
    const retCls = s.total_return > 0 ? 'text-up' : s.total_return < 0 ? 'text-down' : '';
    const cap = s.initial_capital || 1000000;
    const healthColors = { ok: 'bg-green-100 text-green-700', info: 'bg-blue-100 text-blue-700', warn: 'bg-red-100 text-red-700' };
    let html = `
        <div class="grid grid-cols-6 gap-2 mb-2 text-center">
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">起始</div><div class="text-xs font-medium">${s.start_date}</div><div class="text-[10px] text-gray-400 font-mono">本金¥${Math.round(cap).toLocaleString()}</div></div>
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">净值</div><div class="font-bold font-mono">${(s.nav / cap).toFixed(3)}</div><div class="text-[10px] text-gray-400 font-mono">¥${Math.round(s.nav).toLocaleString()}</div></div>
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">累计收益</div><div class="font-bold font-mono ${retCls}">${s.total_return > 0 ? '+' : ''}${s.total_return}%</div></div>
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">最大回撤</div><div class="font-mono text-down">${s.max_drawdown}%</div></div>
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">交易/胜率</div><div class="font-mono text-xs pt-1">${s.trades}笔 / ${s.win_rate}%</div></div>
            <div class="bg-gray-50 rounded p-2"><div class="text-xs text-gray-400">持仓</div><div class="font-mono">${s.positions.length} 只</div></div>
        </div>
        <div class="mb-2 flex items-center gap-2 flex-wrap">
            <span class="px-2 py-0.5 rounded-full text-xs font-medium ${healthColors[s.health.level] || ''}">健康度: ${s.health.message}</span>
            ${s.replay_until ? `<span class="px-2 py-0.5 rounded-full text-xs bg-indigo-100 text-indigo-600">📼 ${s.start_date} ~ ${s.replay_until} 为历史回放, 之后为实时记录</span>` : ''}
        </div>`;
    if (s.positions.length) {
        html += `<p class="text-xs text-gray-400 mb-1">影子持仓: ${s.positions.map(p => `${p['名称'] || p['代码']}(${p['买入价']})`).join('、')}</p>`;
    }
    if (s.pending_orders && s.pending_orders.length) {
        html += `<p class="text-xs text-blue-500 mb-1">待执行挂单 (下一交易日开盘): ${s.pending_orders.map(o => `${o['类型'] === 'buy' ? '买' : '卖'}·${o['代码']}`).join('、')}</p>`;
    }
    if (s.recent_trades && s.recent_trades.length) {
        html += `<details class="mt-1"><summary class="text-xs text-gray-500 cursor-pointer hover:text-gray-700">📜 影子盘交易记录 (最近 ${s.recent_trades.length} 笔)</summary>
            <div class="max-h-48 overflow-auto border border-gray-100 rounded mt-1">
            <table class="w-full text-xs">
                <thead class="bg-gray-50 sticky top-0"><tr>${['代码','名称','买入日','买入价','卖出日','卖出价','盈亏','收益%','原因'].map(c =>
                    `<th class="px-2 py-1 text-left text-gray-500">${c}</th>`).join('')}</tr></thead>
                <tbody class="divide-y divide-gray-50">${s.recent_trades.map(t => {
                    const cls = t['收益%'] > 0 ? 'text-up' : t['收益%'] < 0 ? 'text-down' : '';
                    return `<tr>
                        <td class="px-2 py-1 font-mono text-blue-600">${t['代码']}</td>
                        <td class="px-2 py-1">${t['名称']}</td>
                        <td class="px-2 py-1 font-mono text-gray-500">${t['买入日']}</td>
                        <td class="px-2 py-1 font-mono">${t['买入价']}</td>
                        <td class="px-2 py-1 font-mono text-gray-500">${t['卖出日']}</td>
                        <td class="px-2 py-1 font-mono">${t['卖出价']}</td>
                        <td class="px-2 py-1 font-mono ${cls}">${(t['盈亏'] || 0).toLocaleString()}</td>
                        <td class="px-2 py-1 font-mono ${cls}">${t['收益%'] > 0 ? '+' : ''}${t['收益%']}%</td>
                        <td class="px-2 py-1 text-gray-500">${t['原因']}</td>
                    </tr>`;
                }).join('')}</tbody>
            </table></div></details>`;
    }
    el.innerHTML = html;
}

function resetShadow() {
    if (!confirm('确定清空影子盘重新开始? 已积累的模拟记录将全部删除, 重启后按当前设置的初始资金/持仓上限运行。')) return;
    fetch('/api/shadow/reset', { method: 'POST' }).then(() => loadPositions());
}

// ── 影子盘历史回放初始化 ──
let _replayTimer = null;

function startShadowReplay() {
    const start = document.getElementById('replayStart').value;
    if (!start) { alert('请选择回放起始日期'); return; }
    if (!confirm(`确定从 ${start} 回放到今天?\n\n将清空现有影子盘, 用 P5+大盘择时 规则完整回放历史交易\n(含每笔买卖和净值曲线), 约需 2-3 分钟。\n初始资金/持仓上限按当前设置生效。`)) return;

    fetch('/api/shadow/replay', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ start }),
    })
        .then(r => r.json())
        .then(d => {
            if (d.error) { alert(d.error); return; }
            const btn = document.getElementById('btnReplay');
            if (btn) { btn.disabled = true; }
            _replayTimer = setInterval(pollShadowReplay, 3000);
            pollShadowReplay();
        });
}

function pollShadowReplay() {
    fetch('/api/shadow/replay_status')
        .then(r => r.json())
        .then(st => {
            const btn = document.getElementById('btnReplay');
            if (st.running) {
                if (btn) btn.textContent = `⏳ ${st.progress}% ${st.message}`;
                return;
            }
            clearInterval(_replayTimer); _replayTimer = null;
            if (btn) { btn.disabled = false; btn.textContent = '⏪ 历史回放初始化'; }
            if (st.error) { alert('回放失败: ' + st.error); return; }
            if (st.result) loadPositions();   // 完成后刷新影子盘展示
        });
}

function _fmtNum(v, digits = 2) {
    return v == null ? '-' : (typeof v === 'number' ? v.toFixed(digits) : v);
}

function renderPositions(data) {
    const el = document.getElementById('posContent');
    const chgCell = v => {
        if (v == null) return '<span class="text-gray-400">-</span>';
        const cls = v > 0 ? 'text-up' : v < 0 ? 'text-down' : 'text-flat';
        return `<span class="${cls} font-mono font-medium">${v > 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
    };
    const statusBadge = p => {
        if (p['触发卖点']) return `<span class="px-2 py-0.5 rounded-full text-xs font-bold bg-red-100 text-red-700">${p['状态']}</span>`;
        if (p['状态'] !== '持有') return `<span class="px-2 py-0.5 rounded-full text-xs font-bold bg-amber-100 text-amber-700">${p['状态']}</span>`;
        return `<span class="px-2 py-0.5 rounded-full text-xs font-bold bg-green-100 text-green-700">持有</span>`;
    };

    let html = '';

    // ── 持仓表 ──
    if (!data.positions.length) {
        html += `<p class="text-gray-400 py-4 text-center">还没有录入持仓 — 在上方填入代码/买入价添加, 系统每天自动监控卖点</p>`;
    } else {
        html += `<h4 class="font-semibold text-gray-700 mb-2">持仓监控 <span class="text-xs text-gray-400 font-normal">(数据截止 ${data.max_date}; 卖点规则: 止损/回落止盈/破位MA20/调出名单)</span></h4>
        <table class="w-full text-xs mb-5">
            <thead class="bg-gray-100"><tr>
                ${['代码','名称','买入日','买入价','股数','现价','盈亏%','盈亏额','持仓高点','止损价','跟踪线','状态',''].map(c =>
                    `<th class="px-2 py-2 text-left font-medium text-gray-600 whitespace-nowrap">${c}</th>`).join('')}
            </tr></thead>
            <tbody class="divide-y divide-gray-100">
            ${data.positions.map(p => `<tr class="${p['触发卖点'] ? 'bg-red-50' : ''} hover:bg-blue-50">
                <td class="px-2 py-2 font-mono text-blue-600 cursor-pointer" onclick="showDetail('${p['代码']}')">${p['代码']}</td>
                <td class="px-2 py-2 font-medium">${p['名称']}</td>
                <td class="px-2 py-2 text-gray-500">${p['买入日']}</td>
                <td class="px-2 py-2 font-mono">${_fmtNum(p['买入价'])}</td>
                <td class="px-2 py-2 font-mono">${p['股数'] || '-'}</td>
                <td class="px-2 py-2 font-mono">${_fmtNum(p['现价'])}</td>
                <td class="px-2 py-2">${chgCell(p['盈亏%'])}</td>
                <td class="px-2 py-2 font-mono">${p['盈亏额'] == null ? '-' : p['盈亏额'].toLocaleString()}</td>
                <td class="px-2 py-2 font-mono text-gray-500">${_fmtNum(p['持仓高点'])}</td>
                <td class="px-2 py-2 font-mono text-red-500">${_fmtNum(p['止损价'])}</td>
                <td class="px-2 py-2 font-mono text-amber-600">${p['跟踪线'] == null ? '未启动' : _fmtNum(p['跟踪线'])}</td>
                <td class="px-2 py-2">${statusBadge(p)}</td>
                <td class="px-2 py-2"><button onclick="delPosition(${p.id})" class="text-gray-300 hover:text-red-500 font-bold">✕</button></td>
            </tr>`).join('')}
            </tbody>
        </table>`;
    }

    // ── 今日操作单 ──
    html += `<h4 class="font-semibold text-gray-700 mb-2">📋 今日操作单</h4>`;
    if (data.market_ok === false) {
        html += `<div class="mb-3 p-3 bg-orange-50 border border-orange-300 rounded-lg">
            <p class="text-xs font-bold text-orange-700">⚠ 大盘弱势 (沪深300 低于60日均线) — 建议暂停开新仓, 已有持仓照常按卖点管理</p>
            <p class="text-xs text-orange-500 mt-0.5">依据: 2019-2024回测, 大盘择时把2022年 -53% 降到 -6%</p>
        </div>`;
    }
    if (data.style && data.style.checked && data.style.fail) {
        html += `<div class="mb-3 p-3 bg-purple-50 border border-purple-300 rounded-lg">
            <p class="text-xs font-bold text-purple-700">⚠ 风格失效预警 — 近60日全市场等权跑赢P5 ${data.style.gap} 个点 (等权 ${data.style.eq_ret > 0 ? '+' : ''}${data.style.eq_ret}% vs P5 ${data.style.p5_ret > 0 ? '+' : ''}${data.style.p5_ret}%)</p>
            <p class="text-xs text-purple-500 mt-0.5">进入小票行情, 动量策略易失效 (2023型), 建议降至半仓 (影子盘已自动降仓上限至5只)</p>
        </div>`;
    }
    if (data.sells.length) {
        html += `<div class="mb-3 p-3 bg-red-50 border border-red-200 rounded-lg">
            <p class="text-xs font-bold text-red-700 mb-1">卖出提示 (次日开盘执行):</p>
            ${data.sells.map(p => `<p class="text-xs text-red-600">· ${p['代码']} ${p['名称']} — ${p['状态']} (现价 ${_fmtNum(p['现价'])}, 盈亏 ${_fmtNum(p['盈亏%'])}%)</p>`).join('')}
        </div>`;
    }
    if (data.watch.length) {
        html += `<div class="mb-3 p-3 bg-amber-50 border border-amber-200 rounded-lg">
            <p class="text-xs font-bold text-amber-700 mb-1">关注 (未触发卖点, 但已跌出P5名单, 下次调仓考虑换仓):</p>
            ${data.watch.map(p => `<p class="text-xs text-amber-700">· ${p['代码']} ${p['名称']} (盈亏 ${_fmtNum(p['盈亏%'])}%)</p>`).join('')}
        </div>`;
    }
    if (!data.sells.length && !data.watch.length && data.positions.length) {
        html += `<p class="text-xs text-green-600 mb-3">✓ 持仓全部正常, 无卖出信号</p>`;
    }
    if (data.buys.length) {
        const bud = data.slot_budget;
        html += `<div class="p-3 bg-green-50 border border-green-200 rounded-lg">
            <p class="text-xs font-bold text-green-700 mb-1">买入候选 (P5 排名前列且今日买点触发, 未持有)${bud ? ` — 单只预算约 ¥${Math.round(bud).toLocaleString()}` : ''}:</p>
            <table class="w-full text-xs mt-1">
                <thead><tr>${['代码','名称','行业','现价','一手需','涨跌%','score','止损参考'].map(c =>
                    `<th class="px-2 py-1 text-left text-green-800">${c}</th>`).join('')}</tr></thead>
                <tbody>${data.buys.map(b => `<tr class="hover:bg-green-100 cursor-pointer ${b['超预算'] ? 'opacity-60' : ''}" onclick="showDetail('${b['代码']}')">
                    <td class="px-2 py-1 font-mono text-blue-600">${b['代码']}</td>
                    <td class="px-2 py-1">${b['名称']}${b['超预算'] ? ' <span class="px-1 rounded bg-red-100 text-red-600 text-[10px]">超预算</span>' : ''}</td>
                    <td class="px-2 py-1 text-gray-500">${b['行业'] || '-'}</td>
                    <td class="px-2 py-1 font-mono">${_fmtNum(b['现价'])}</td>
                    <td class="px-2 py-1 font-mono ${b['超预算'] ? 'text-red-500' : 'text-gray-500'}">${b['一手需'] != null ? b['一手需'].toLocaleString() : '-'}</td>
                    <td class="px-2 py-1">${chgCell(b['涨跌%'])}</td>
                    <td class="px-2 py-1 font-mono font-bold text-orange-600">${_fmtNum(b['score'], 1)}</td>
                    <td class="px-2 py-1 font-mono text-red-500">${_fmtNum(b['止损参考'])}</td>
                </tr>`).join('')}</tbody>
            </table>
        </div>`;
    } else {
        html += `<p class="text-xs text-gray-400">今日无新的买点触发候选</p>`;
    }

    el.innerHTML = html;
}

function addPosition() {
    const code = document.getElementById('posCode').value.trim();
    const price = parseFloat(document.getElementById('posPrice').value);
    const date = document.getElementById('posDate').value;
    const shares = parseInt(document.getElementById('posShares').value) || 0;
    if (!code || !price) { alert('请填写代码和买入价'); return; }

    fetch('/api/positions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code, entry_price: price, entry_date: date, shares }),
    })
        .then(r => r.json())
        .then(data => {
            if (data.error) { alert(data.error); return; }
            document.getElementById('posCode').value = '';
            document.getElementById('posPrice').value = '';
            document.getElementById('posShares').value = '';
            loadPositions();
        });
}

function delPosition(id) {
    if (!confirm('确定删除这条持仓记录?')) return;
    fetch(`/api/positions/${id}`, { method: 'DELETE' })
        .then(() => loadPositions());
}

// ── 回测 (vectorbt) ──
let _btChartInstance = null;
let _btPollTimer = null;
let _btResizeHandler = null;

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
    const engine = document.getElementById('btEngine')?.value || 'classic';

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
        body: JSON.stringify({ start, end, capital, max_pos: maxPos, engine }),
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

            // P5引擎: 渲染逐笔交易流水
            const tradesEl = document.getElementById('btTrades');
            if (tradesEl) {
                if (data.trades && data.trades.length) {
                    const fmtP = v => v == null ? '-' : (typeof v === 'number' ? v.toFixed(2) : v);
                    tradesEl.innerHTML = `
                        <h4 class="font-semibold text-gray-700 mb-2">交易流水 <span class="text-xs text-gray-400 font-normal">(${data.trades_source}, ${data.trades.length} 条事件, 按时间排序)</span></h4>
                        <div class="max-h-80 overflow-auto border border-gray-100 rounded-lg">
                        <table class="w-full text-xs">
                            <thead class="bg-gray-100 sticky top-0"><tr>
                                ${['日期','操作','代码','名称','价格','股数','盈亏','收益%','原因'].map(c =>
                                    `<th class="px-2 py-2 text-left font-medium text-gray-600 whitespace-nowrap">${c}</th>`).join('')}
                            </tr></thead>
                            <tbody class="divide-y divide-gray-50">
                            ${data.trades.map(t => {
                                const isBuy = t.action === '买入';
                                const actCls = isBuy ? 'text-blue-600' : (t.pnl > 0 ? 'text-up' : t.pnl < 0 ? 'text-down' : 'text-gray-500');
                                const pnlCls = t.pnl > 0 ? 'text-up' : t.pnl < 0 ? 'text-down' : 'text-gray-400';
                                return `<tr class="hover:bg-purple-50">
                                    <td class="px-2 py-1.5 font-mono text-gray-500">${t.date}</td>
                                    <td class="px-2 py-1.5 font-bold ${actCls}">${t.action}</td>
                                    <td class="px-2 py-1.5 font-mono text-blue-600 cursor-pointer" onclick="showDetail('${t.code}')">${t.code}</td>
                                    <td class="px-2 py-1.5">${t.name}</td>
                                    <td class="px-2 py-1.5 font-mono">${fmtP(t.price)}</td>
                                    <td class="px-2 py-1.5 font-mono">${t.shares || '-'}</td>
                                    <td class="px-2 py-1.5 font-mono ${pnlCls}">${t.pnl == null ? '-' : t.pnl.toLocaleString()}</td>
                                    <td class="px-2 py-1.5 font-mono ${pnlCls}">${t.ret_pct == null ? '-' : (t.ret_pct > 0 ? '+' : '') + t.ret_pct + '%'}</td>
                                    <td class="px-2 py-1.5 text-gray-500">${t.reason || '-'}</td>
                                </tr>`;
                            }).join('')}
                            </tbody>
                        </table></div>`;
                } else {
                    tradesEl.innerHTML = '';
                }
            }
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

    if (_btResizeHandler) window.removeEventListener('resize', _btResizeHandler);
    _btResizeHandler = () => {
        if (_btChartInstance && container.clientWidth > 0) {
            _btChartInstance.applyOptions({ width: container.clientWidth });
        }
    };
    window.addEventListener('resize', _btResizeHandler);
}

// ── 移动端布局 ──
function toggleSidebar() {
    document.body.classList.toggle('sidebar-open');
    closeHeaderMenu();
}

function closeSidebar() {
    document.body.classList.remove('sidebar-open');
}

function toggleHeaderMenu() {
    const menu = document.getElementById('headerMenu');
    if (!menu) return;
    menu.classList.toggle('hidden');
    closeSidebar();
}

function closeHeaderMenu() {
    const menu = document.getElementById('headerMenu');
    if (menu) menu.classList.add('hidden');
}

document.addEventListener('click', (e) => {
    const menu = document.getElementById('headerMenu');
    const btn = document.getElementById('btnHeaderMenu');
    if (!menu || menu.classList.contains('hidden')) return;
    if (menu.contains(e.target) || (btn && btn.contains(e.target))) return;
    closeHeaderMenu();
});

window.addEventListener('resize', () => {
    if (window.innerWidth > 900) {
        closeSidebar();
        closeHeaderMenu();
    }
});

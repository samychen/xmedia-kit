/* ---------------- 项目导航面板（HF 左栏的 Projects 形态） ----------------
 * 左栏第一 tab：项目列表（真帧缩略图卡）+ 新建空白工程入口。
 * 编辑器内不离开即可切换项目（location.href 跳转，docking 重播）。 */
import { api } from "../shared/api-client.js";
import { $, escHtml, log } from "../shared/dom.js";

/* 按背景色亮度选封面标题色：深底白字、浅底深字，保证可读。 */
function coverTextColor(bg) {
  var m = /^#?([0-9a-fA-F]{6})$/.exec(String(bg || ""));
  if (!m) return "#ffffff";
  var n = parseInt(m[1], 16);
  var lum = 0.299 * ((n >> 16) & 255) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255);
  return lum > 150 ? "#1f1d1a" : "#ffffff";
}

export function projectsRender() {
  var view = $("projects-view");
  if (!view) return;
  view.innerHTML = '<div class="sb-empty">加载项目列表…</div>';
  api("/api/projects").then(function (r) {
    renderList(view, r.projects || []);
  }).catch(function (e) {
    view.innerHTML = '<div class="sb-empty">项目列表加载失败：' +
        escHtml(e.message) + "</div>";
  });
}

function renderList(view, projects) {
  view.replaceChildren();

  /* 新建入口：编辑器内直接建空白工程并进入，不再跳外围项目管理页 */
  var mkNew = document.createElement("button");
  mkNew.type = "button";
  mkNew.className = "pj-new";
  mkNew.innerHTML = "<b>＋ 新建视频</b><i>直接新建空白工程，留在编辑器里</i>";
  mkNew.onclick = function () {
    mkNew.disabled = true;
    api("/api/project/create", { blank: true }).then(function (r2) {
      location.href = r2.url + "?fresh=1";
    }).catch(function (e) {
      mkNew.disabled = false;
      log("新建失败：" + e.message, "err");
    });
  };
  view.appendChild(mkNew);

  /* 项目列表（真帧缩略图卡，当前项目高亮） */
  var sec = document.createElement("div");
  sec.className = "pj-sec";
  sec.textContent = "项目 " + projects.length;
  view.appendChild(sec);
  var grid = document.createElement("div");
  grid.className = "pj-nav";
  if (!projects.length) {
    grid.innerHTML = '<div class="sb-empty">还没有项目——上方从灵感或向导开始</div>';
  }
  var cur = (location.pathname.match(/\/project\/([\w-]+)/) || [])[1] || "";
  projects.forEach(function (p) {
    var card = document.createElement("a");
    card.className = "pj-nav-card" + (p.name === cur ? " cur" : "");
    card.href = "/project/" + p.name;
    card.innerHTML =
      '<div class="pj-thumb" style="background:' + escHtml(p.bg || "#0f1117") + '">' +
      '<span class="pj-thumb-title" style="color:' +
      coverTextColor(p.bg) + '">' + escHtml(p.title || p.name) + "</span>" +
      '<img src="/api/project-thumb/' + encodeURIComponent(p.name) + '" alt="" ' +
      'onerror="this.classList.add(\'miss\')"></div>' +
      '<div class="pj-nname">' + escHtml(p.name) + "</div>" +
      '<div class="pj-nmeta">' + p.scenes + " 场景 · " +
      escHtml(p.updated) + "</div>" +
      '<button class="pj-del" type="button" title="删除项目">⌫</button>';
    var delBtn = card.querySelector(".pj-del");
    var armed = false;
    delBtn.onclick = function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      if (!armed) {
        // 两步确认，不依赖 window.confirm（部分浏览器会静默拦截弹窗）。
        // 不设超时：按钮变「确认删除」后保持，直到再点一次或列表重绘。
        armed = true;
        delBtn.classList.add("armed");
        delBtn.textContent = "确认删除";
        log("再点一次确认删除「" + p.name + "」", "warn");
        return;
      }
      delBtn.disabled = true;
      api("/api/project/delete", { name: p.name }).then(function () {
        log("项目已删除：" + p.name, "ok");
        if (p.name !== cur) {
          projectsRender();
          return null;
        }
        // 删的是当前打开的项目：跳到剩余最近项目；一个不剩就新建空白工程
        return api("/api/projects").then(function (r2) {
          var rest = r2.projects || [];
          if (rest.length) {
            location.href = "/project/" + rest[0].name + "?fresh=1";
            return null;
          }
          return api("/api/project/create", { blank: true }).then(function (r3) {
            location.href = r3.url + "?fresh=1";
          });
        });
      }).catch(function (e) {
        delBtn.disabled = false;
        armed = false;
        delBtn.classList.remove("armed");
        delBtn.textContent = "⌫";
        log("删除失败：" + e.message, "err");
      });
    };
    grid.appendChild(card);
  });
  view.appendChild(grid);
}

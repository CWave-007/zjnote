{
 "openapi": "3.1.0",
 "info": {
  "title": "zjnote",
  "description": "本地优先的科研阅读与问答工作台",
  "version": "1.54.0"
 },
 "paths": {
  "/api/v1/presence": {
   "post": {
    "summary": "Presence",
    "description": "页面心跳 / 告别。`{\"bye\": true}` = 最后一个页面已关闭。",
    "operationId": "presence_api_v1_presence_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/presence/state": {
   "get": {
    "summary": "Presence State",
    "description": "给门禁/排障看的状态（是否已收到告别、是否排队等待退出）。",
    "operationId": "presence_state_api_v1_presence_state_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/shutdown": {
   "post": {
    "summary": "Shutdown",
    "description": "**停止服务**（仅本机回环 + 必须显式 `confirm:\"stop\"`）。\n\n为什么两道闸：这条接口会结束进程，绝不能是个 GET 就能触发的\"随便点一下就没了\"；\n非回环来源一律 403（防止局域网里别的机器把服务停掉）。",
    "operationId": "shutdown_api_v1_shutdown_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/ready": {
   "get": {
    "summary": "Ready",
    "description": "轻量就绪探针（v1.54.0）：不做任何 COUNT/统计/预算查询；启动器/复用扫描用它。\n\n`/health` 要跑库统计与预算（冷库 2.8s+，大库/预热时更慢）；启动器每 200ms 轮询健康\n会与 FTS 预热争用，实测出现「后台启动未就绪（90s）→回退前台」。ready 只报版本/pid。",
    "operationId": "ready_api_v1_ready_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/health": {
   "get": {
    "summary": "Health",
    "description": "健康检查 + 首页统计。\n\nv1.22.0（R21-③）：**这条接口是启动阻塞点**（前端 `boot()` 等它才渲染任何视图）。\n旧实现每次跑 8 个 `COUNT(*)` + `chunks` 分组 + 用量汇总，1.3 GB 库放在 `/mnt/e`\n上实测 2.8 s —— 用户看到的就是\"点任何页签都要等好几秒\"。\n现在：统计与用量上限走 60 s 记忆（写路径会清），版本/构建号仍然实时。",
    "operationId": "health_api_v1_health_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/stats": {
   "get": {
    "summary": "Stats Lite",
    "description": "**顶栏计数**（v1.32.0 / 第 31 轮）：只回 3 个便宜计数，3 s 记忆。\n\n为什么不复用 `/api/v1/health`：那条要跑 8 个 COUNT + chunks 分组，1.4 GB 库实测 **2.8 s**，\n还得带 token 用量与 build；顶栏要的是\"导入完立刻能变\"的轻量轮询。",
    "operationId": "stats_lite_api_v1_stats_get",
    "parameters": [
     {
      "name": "fresh",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Fresh"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doctor": {
   "get": {
    "summary": "Doctor",
    "operationId": "doctor_api_v1_doctor_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/papers": {
   "get": {
    "summary": "Papers",
    "operationId": "papers_api_v1_papers_get",
    "parameters": [
     {
      "name": "q",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Q"
      }
     },
     {
      "name": "domain",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Domain"
      }
     },
     {
      "name": "status",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Status"
      }
     },
     {
      "name": "per",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 40,
       "title": "Per"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Page"
      }
     },
     {
      "name": "sort",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "added",
       "title": "Sort"
      }
     },
     {
      "name": "order",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "desc",
       "title": "Order"
      }
     },
     {
      "name": "translated",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Translated"
      }
     },
     {
      "name": "tax",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Tax"
      }
     },
     {
      "name": "collection",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Collection"
      }
     },
     {
      "name": "doc_type",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Type"
      }
     },
     {
      "name": "meta_status",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Meta Status"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/citations": {
   "get": {
    "summary": "Doc Citations",
    "description": "**一篇文献的多种引用格式**（v1.33.0 第 32 轮·C；用户第 ④ 条）。\n\n`style` 为空 → 返回全部（`auto/gbt7714/ieee/acl/bibtex/plain`）；\n指定一个 → 只返回那一个（复制单个风格时更省）。**不返回笔记/分类**，比 `/paper` 轻。",
    "operationId": "doc_citations_api_v1_doc_citations_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "style",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Style"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/paper": {
   "get": {
    "summary": "Paper",
    "operationId": "paper_api_v1_paper_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "delete": {
    "summary": "Paper Delete",
    "description": "**彻底删除**一篇文献（不可恢复）。\n\n必须有 `confirm=<标题前 12 个字符>`（大小写、空白不敏感），否则 400——\n这不是形式主义：删除会同时清掉 PDF / 译文 / 图内文字 / 版面 / 分类归属，\n并把引用它的综述切片标 stale。",
    "operationId": "paper_delete_api_v1_paper_delete",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "confirm",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Confirm"
      }
     },
     {
      "name": "force",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Force"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/collections": {
   "get": {
    "summary": "Collections List",
    "description": "手动分类列表（用户自己命名的研究分类）。",
    "operationId": "collections_list_api_v1_collections_get",
    "parameters": [
     {
      "name": "with_docs",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "With Docs"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "post": {
    "summary": "Collections Create",
    "operationId": "collections_create_api_v1_collections_post",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/collections/{slug}": {
   "patch": {
    "summary": "Collections Update",
    "operationId": "collections_update_api_v1_collections__slug__patch",
    "parameters": [
     {
      "name": "slug",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "delete": {
    "summary": "Collections Delete",
    "operationId": "collections_delete_api_v1_collections__slug__delete",
    "parameters": [
     {
      "name": "slug",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/collections/{slug}/docs": {
   "get": {
    "summary": "Collections Docs",
    "operationId": "collections_docs_api_v1_collections__slug__docs_get",
    "parameters": [
     {
      "name": "slug",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "post": {
    "summary": "Collections Docs Add",
    "description": "加入/移出论文：{\"doc_ids\": [...], \"action\": \"add\"|\"remove\"}。",
    "operationId": "collections_docs_add_api_v1_collections__slug__docs_post",
    "parameters": [
     {
      "name": "slug",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/paper/tax": {
   "post": {
    "summary": "Paper Tax Set",
    "description": "手动指定一篇的学科分类（写 source='manual'，自动重分类不再覆盖）。",
    "operationId": "paper_tax_set_api_v1_paper_tax_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/paper/meta": {
   "patch": {
    "summary": "Paper Meta Edit",
    "description": "**改元数据**（B2-04）：白名单字段 + 校验 + 审计 + 原子写 + 派生刷新。\n\n为什么要这个端点：非标准 PDF（扫描件/CNKI/自出版/预印本）的标题、作者、年份、\n类型、出版社、ISBN、学位、导师在入库后**只能靠重导入纠正**，而界面此前只能改分类\n（`POST /paper/tax`）。用户诉求「能自己把元数据改对」因此落在这里。\n\n- 白名单：`title/authors/year/venue/doi/arxiv/doc_type/meta_status/publisher/isbn/degree/advisor`\n  （未知键 → 400；`status/tags/added` 等用户字段与派生列不可写，也不被删除）；\n- 校验：空标题拒绝、年份 1800–2100、`doc_type`/`meta_status` 枚举；\n- 只读：`create_app(readonly=True)`（P1-1 隔离 / 真库只读回归）→ 403；\n- `dry_run=true`：只回 before/after，**零字节写出**（不写审计，因为没改数据）；\n- 写入：审计先行 → `meta.json` 原子写（沿用原缩进，未编辑字段逐字节不变）→\n  `documents` 行 + meta 块 + `ref.bib` 即时刷新（改完列表/详情/引用立刻一致）。",
    "operationId": "paper_meta_edit_api_v1_paper_meta_patch",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/taxonomy": {
   "get": {
    "summary": "Taxonomy Tree",
    "description": "规范门类树（门类 → 一级 → 方向），供筛选器/改分类下拉使用。",
    "operationId": "taxonomy_tree_api_v1_taxonomy_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/pdf": {
   "get": {
    "summary": "Pdf",
    "operationId": "pdf_api_v1_pdf_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/page.png": {
   "get": {
    "summary": "Page Png",
    "operationId": "page_png_api_v1_doc_page_png_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Page"
      }
     },
     {
      "name": "dpi",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 130,
       "title": "Dpi"
      }
     },
     {
      "name": "v",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "V"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/layout": {
   "get": {
    "summary": "Doc Layout",
    "operationId": "doc_layout_api_v1_doc_layout_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "anyOf": [
        {
         "type": "integer"
        },
        {
         "type": "null"
        }
       ],
       "title": "Page"
      }
     },
     {
      "name": "from_page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "From Page"
      }
     },
     {
      "name": "to_page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "To Page"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/translate": {
   "post": {
    "summary": "Doc Translate",
    "operationId": "doc_translate_api_v1_doc_translate_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/batch/notes": {
   "post": {
    "summary": "Batch Notes",
    "description": "**批量精读**（v1.36.0·B2）：把\"逐篇生成精读笔记\"包成一个后台任务。\n\n语义**完全复用既有 `notes_gen` 链路**（与单篇精读同一个函数、同一个 note 档位\n`tldr|full`），这里只负责排队与进度，不新增任何生成逻辑、不新造任务类型。",
    "operationId": "batch_notes_api_v1_batch_notes_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/batch/translate": {
   "post": {
    "summary": "Batch Translate",
    "description": "**文献池批量翻译**（v1.30.0 / P4）。`dry_run=True` 只回计划与预算估算。\n\n默认**只翻缺译文的页**（没有 sidecar 的页 + sidecar 落后于版面的页）；\n`force=True` 才是\"强制重译\"（每一页都重翻，且绕开 LLM 缓存）。\n启动前先估算 token，超预算/超单次上限一律**拒绝启动**（v1.29.0 那次 $0.42 自伤循环的教训）。",
    "operationId": "batch_translate_api_v1_batch_translate_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/terms": {
   "get": {
    "summary": "Doc Terms Get",
    "description": "查看某篇的**文档级术语表**（v1.33.0 / 第 32 轮·D）。",
    "operationId": "doc_terms_get_api_v1_doc_terms_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "post": {
    "summary": "Doc Terms Build",
    "description": "**建模/重建**该篇术语表（每篇一次 LLM 调用；`force` 才重跑）。",
    "operationId": "doc_terms_build_api_v1_doc_terms_post",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/terms/status": {
   "get": {
    "summary": "Doc Terms Status",
    "description": "文档术语表**后台建模状态**（P2-B）：交互翻译不再同步等术语表，前端可据此提示。\n\n返回 `state`：`ready|building|failed|missing|skipped`；\n`missing` = 还没有人请求过（第一次交互翻译会派后台任务）。",
    "operationId": "doc_terms_status_api_v1_doc_terms_status_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/translate/strings": {
   "post": {
    "summary": "Doc Translate Strings",
    "description": "批量短串翻译（v1.10.0）：图表**表头列名**专用。\n\nA 档口径：只译 caption + 表头，单元格与数值保持原文。\n走 `translate_strings()`（JSON 进 JSON 出，按 prompt 版本缓存，重复调用基本免费）。",
    "operationId": "doc_translate_strings_api_v1_doc_translate_strings_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/translation": {
   "get": {
    "summary": "Doc Translation Cached",
    "description": "**只读缓存**的整页译文（不调模型）。v1.14.0（P1-3）：阅读器首跳先问这个。\n\n为什么：旧实现进入阅读器就直接打 `/doc/translate/blocks`，首调会**整页翻译**，\n大页要 30–60s，期间卡片全是英文——用户看到的就是\"进去是英文，点一下才有译文\"。\n有 sidecar 时这里毫秒级返回，首帧即中文。",
    "operationId": "doc_translation_cached_api_v1_doc_translation_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Page"
      }
     },
     {
      "name": "target",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "zh",
       "title": "Target"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/translate/blocks": {
   "post": {
    "summary": "Doc Translate Blocks",
    "description": "**按块翻译**：`indices` 非空 ⇒ **真增量**（只翻这些块，写半页 sidecar）；空 ⇒ 整页。\n\n历史（v1.39.1 / 第三十九轮 B3）：这里读 `indices` 却**从未使用**，函数体一律整页\n`translate_page` —— 前端的\"按 5 块一批、边到边显示\"只是**前端幻觉**（第一批就翻完）。\n第四十八轮 P2-B 把这层语义做实（满足\"首屏优先\"）：\n\n· `indices` = **版面块下标**（服务端按 `layout.blocks` 下标取块，前端不要先过滤 junk）；\n· 只翻指定块 → `translate_blocks()`（与整页路径**同一条**块级管线，逐块等价）；\n· 结果并进**半页 sidecar**：`complete:false` + `pending_ids`，全部该译块有译文后才 `complete:true`；\n· **术语表不在热路径**：`terms_wait=False` ⇒ 没有文档术语表就后台建（`ensure_build`，同篇单飞），\n  本次立刻用领域表先翻；响应带 `terms_pending` 供前端提示；\n· `priority`（\"high\"/\"normal\"/\"low\"）只记录排程意图，不改变翻译内容；\n· 兼容：老前端不传 `indices`（或传 `[]`）⇒ 整页翻译，行为与旧版一致。",
    "operationId": "doc_translate_blocks_api_v1_doc_translate_blocks_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/translate/block": {
   "post": {
    "summary": "Doc Translate Block",
    "description": "单块重译（可带\"太生硬/术语错\"等意见），结果永久落盘。",
    "operationId": "doc_translate_block_api_v1_doc_translate_block_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/import/zotero": {
   "post": {
    "summary": "Import Zotero",
    "description": "从 Zotero 导入（CSL-JSON / BibTeX 文件，v1.26.0 S6）。\n\n只导**元数据**（Zotero 文件导出拿不到本地 PDF 路径）→ 条目带 `pdf_missing=true`，\n前端提示\"待补 PDF\"。去重三档：DOI → arXiv → 标题相似度。`dry_run=true` 只预览不落盘。",
    "operationId": "import_zotero_api_v1_import_zotero_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/import/zotero/rollback": {
   "post": {
    "summary": "Import Zotero Rollback",
    "operationId": "import_zotero_rollback_api_v1_import_zotero_rollback_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/glossary": {
   "get": {
    "summary": "Doc Glossary",
    "description": "库级术语表（可选按文档领域过滤）+ 该文档的人工覆盖。",
    "operationId": "doc_glossary_api_v1_doc_glossary_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/glossary/domain": {
   "get": {
    "summary": "Glossary Domain",
    "description": "**领域术语表**（v1.34.0 第 33 轮·P3）：聚合 + 人工表，0 模型调用。\n\n数据来源：`data/glossary/<domain>__*.json`（每篇文档术语表）+ `data/glossary/domain__<d>.json`\n（用户点\"生成\"后的领域表，优先）+ `domains/**/glossary.md`（人工表，最高优先）。\n同一术语多个译法时按**篇数多数票**取主译法，其余进 `alts`（不隐藏分歧）。",
    "operationId": "glossary_domain_api_v1_glossary_domain_get",
    "parameters": [
     {
      "name": "domain",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Domain"
      }
     },
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 400,
       "title": "Limit"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/glossary/domain/build": {
   "post": {
    "summary": "Glossary Domain Build",
    "description": "**生成**领域术语表（1 次模型调用/领域，落盘缓存）。用户点了才花。",
    "operationId": "glossary_domain_build_api_v1_glossary_domain_build_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/debug/diag": {
   "get": {
    "summary": "Debug Diag Get",
    "description": "无头验收用：GET 版诊断上报（sendBeacon / Image 均可，页面关闭也能送达）。",
    "operationId": "debug_diag_get_api_v1_debug_diag_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Page"
      }
     },
     {
      "name": "mode",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Mode"
      }
     },
     {
      "name": "layout",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Layout"
      }
     },
     {
      "name": "col",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Col"
      }
     },
     {
      "name": "blocks",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Blocks"
      }
     },
     {
      "name": "sentences",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Sentences"
      }
     },
     {
      "name": "cards",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Cards"
      }
     },
     {
      "name": "overlaps",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Overlaps"
      }
     },
     {
      "name": "bad",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Bad"
      }
     },
     {
      "name": "spans",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Spans"
      }
     },
     {
      "name": "w",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "W"
      }
     },
     {
      "name": "h",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "H"
      }
     },
     {
      "name": "pdf",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Pdf"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "post": {
    "summary": "Debug Diag",
    "description": "前端几何自检上报（仅用于无头浏览器验收，落 data/logs/reader_diag.jsonl）。",
    "operationId": "debug_diag_api_v1_debug_diag_post",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/debug/trim": {
   "post": {
    "summary": "Debug Trim",
    "description": "把已释放但未归还内核的堆内存退回去（`gc.collect()` + `malloc_trim(0)`）。\n\nv1.39.0（第三十九轮 P1）：实测\"全新进程跑 192 页版面 → RSS 989 MB，\n而 Python 侧缓存总共只有 17.5 MB\" ⇒ 内存被 glibc arena 占着没还。\n本端点**只影响分配器状态**，不改变任何对象内容；返回 before/after 便于度量。\n仅回环可访问（与 `/api/v1/shutdown` 同款护栏）。",
    "operationId": "debug_trim_api_v1_debug_trim_post",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/debug/mem": {
   "get": {
    "summary": "Debug Mem",
    "description": "**只读**内存画像：进程 RSS / 线程数 / 每一个模块级缓存的条目数与估算体积。\n\nv1.39.0（第三十九轮 P1）：用户报\"用着用着就变卡\"，实测老化实例 RSS 5.72 GB\n而宿主只有 7.8 GB —— 但**没有归因就没法改**。这个端点把 `core/meminfo.py` 的\n登记表量出来，用于\"改造前/改造后\"的 A/B。\n边界：不触发任何重算、不改任何缓存；`deep=0` 只报条目数（更快）；\n`scan=1` 额外做一次\"全模块容器扫描\"（兜底找没登记的泄漏点）。",
    "operationId": "debug_mem_api_v1_debug_mem_get",
    "parameters": [
     {
      "name": "deep",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Deep"
      }
     },
     {
      "name": "scan",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Scan"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/figure_img": {
   "get": {
    "summary": "Doc Figure Img",
    "description": "图卡用图（v1.12.0，F2）：`data/figures/<doc>/p<page>_<idx>.png`。\n\n没有现成文件时**不现场渲染整页**——那会把一次卡片渲染变成一次 PDF 光栅化，\n而且没有 rect 也不知道裁哪里。缺失即 404，前端显示\"图未生成\"占位（可重跑布局）。",
    "operationId": "doc_figure_img_api_v1_doc_figure_img_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Page"
      }
     },
     {
      "name": "idx",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Idx"
      }
     },
     {
      "name": "v",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "V"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/paper/delete-impact": {
   "get": {
    "summary": "Paper Delete Impact",
    "description": "删除前的**影响清单**（只读；v1.24.0，R23-E）。",
    "operationId": "paper_delete_impact_api_v1_paper_delete_impact_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/figures": {
   "get": {
    "summary": "Doc Figures",
    "description": "图内文字（v1.19.0，R18-②：**识别与翻译解耦**）。\n\n- `translate=false` → 只识别（本地 OCR/吸附），不调模型；\n- `translate=true`（默认）→ 识别后尽力翻译，**翻译失败也返回 200**（带 untranslated 计数）；\n- 只有\"连 OCR 都跑不了\"才 500，且 body 带 `stage`/`retryable` 供前端决定是否给重试。",
    "operationId": "doc_figures_api_v1_doc_figures_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 1,
       "title": "Page"
      }
     },
     {
      "name": "target",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "zh",
       "title": "Target"
      }
     },
     {
      "name": "force",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Force"
      }
     },
     {
      "name": "translate",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": true,
       "title": "Translate"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/doc/figure_rebuild": {
   "post": {
    "summary": "Doc Figure Rebuild",
    "description": "**只重建这一张卡**的图内文字（v1.30.0 / P2b）。\n\n旧方案只有\"重建这一页\"：用户点一次失败后没有别的路，而且整页重建的成本是单卡的 N 倍。\n这里只跑 `fig_idx` 那一个区域（≈1 次 OCR + 该区翻译），其余区域一字不动。",
    "operationId": "doc_figure_rebuild_api_v1_doc_figure_rebuild_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/locate": {
   "get": {
    "summary": "Locate",
    "operationId": "locate_api_v1_locate_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Doc Id"
      }
     },
     {
      "name": "page",
      "in": "query",
      "required": true,
      "schema": {
       "type": "integer",
       "title": "Page"
      }
     },
     {
      "name": "cs",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Cs"
      }
     },
     {
      "name": "ce",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 0,
       "title": "Ce"
      }
     },
     {
      "name": "quote",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Quote"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/search": {
   "get": {
    "summary": "Search",
    "operationId": "search_api_v1_search_get",
    "parameters": [
     {
      "name": "q",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Q"
      }
     },
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 12,
       "title": "Limit"
      }
     },
     {
      "name": "domains",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Domains"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/ask": {
   "post": {
    "summary": "Ask",
    "description": "提问：**后台跑**（返回 job_id），切页不打断；完成后答案同时落问答历史。\n\npayload: {question, limit?, domains?, bg?(默认 true), thread_id?, source?{doc,page,block,para,title}}",
    "operationId": "ask_api_v1_ask_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/ask/history": {
   "get": {
    "summary": "Ask History List",
    "operationId": "ask_history_list_api_v1_ask_history_get",
    "parameters": [
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 30,
       "title": "Limit"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/ask/thread/{thread_id}": {
   "delete": {
    "summary": "Ask Thread Delete",
    "operationId": "ask_thread_delete_api_v1_ask_thread__thread_id__delete",
    "parameters": [
     {
      "name": "thread_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Thread Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "get": {
    "summary": "Ask Thread",
    "operationId": "ask_thread_api_v1_ask_thread__thread_id__get",
    "parameters": [
     {
      "name": "thread_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Thread Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/notes": {
   "get": {
    "summary": "Notes List",
    "operationId": "notes_list_api_v1_notes_get",
    "parameters": [
     {
      "name": "doc_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Doc Id"
      }
     },
     {
      "name": "kind",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Kind"
      }
     },
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 200,
       "title": "Limit"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "post": {
    "summary": "Notes Create",
    "operationId": "notes_create_api_v1_notes_post",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/notes/{note_id}": {
   "patch": {
    "summary": "Notes Update",
    "operationId": "notes_update_api_v1_notes__note_id__patch",
    "parameters": [
     {
      "name": "note_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Note Id"
      }
     }
    ],
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "delete": {
    "summary": "Notes Delete",
    "description": "删除笔记。v1.42.0（C3）：不存在 ⇒ **404**（旧实现 200 + `{\"deleted\": false}`）。",
    "operationId": "notes_delete_api_v1_notes__note_id__delete",
    "parameters": [
     {
      "name": "note_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Note Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/notes/sync": {
   "post": {
    "summary": "Notes Sync",
    "operationId": "notes_sync_api_v1_notes_sync_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/surveys": {
   "get": {
    "summary": "Surveys",
    "operationId": "surveys_api_v1_surveys_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/survey": {
   "get": {
    "summary": "Survey",
    "operationId": "survey_api_v1_survey_get",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     },
     {
      "name": "run_id",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Run Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/runs": {
   "get": {
    "summary": "Survey Runs",
    "operationId": "survey_runs_api_v1_survey_runs_get",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/churn": {
   "get": {
    "summary": "Survey Churn",
    "description": "切片过期程度（红/黄/绿点）——纯读表，毫秒级。\n\nv1.28.0（R27-⑦）：用户要的是\"综述首页『学科切片』一列上的小圆点\"：\n绿 ≤±5%、黄 ±5–10%（建议更新）、红 >±10%（强烈建议更新）。\n口径 = 当前论文集 vs 该切片**当前选用版本**编译时的论文集（对称差 / 基线篇数）。\n数据由 `slices.register()`（论文集合变化时）与 `runs.save()`（新版本时）维护，\n这里只读——因为 `load_papers()` 实测 67 s，页面打开时绝不能再现算。",
    "operationId": "survey_churn_api_v1_survey_churn_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/compile": {
   "post": {
    "summary": "Survey Compile",
    "operationId": "survey_compile_api_v1_survey_compile_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/outline": {
   "post": {
    "summary": "Survey Outline",
    "description": "手动分类 → 综述大纲（第一段，v1.18.0 R17-③）。\n\n返回 job_id；完成后 `GET /api/v1/survey/outline?slug=` 取大纲，\n用户确认（可改名/剔除组）后把 outline 传回 `/api/v1/survey/compile` 成文。",
    "operationId": "survey_outline_api_v1_survey_outline_post",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "get": {
    "summary": "Survey Outline Get",
    "description": "取当前大纲（含校验结果）。\n\nv1.28.0（R27-②）：大纲搬到 `survey_outlines` 后，这里先读新表；\n旧库（大纲还写在 `survey_runs` 里）走 `legacy_current` 兼容，升级后\"上次大纲\"不丢。",
    "operationId": "survey_outline_get_api_v1_survey_outline_get",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "put": {
    "summary": "Survey Outline Put",
    "description": "**保存用户编辑过的大纲**（v1.34.0 / P2）。\n\n为什么需要：旧实现只能\"生成→成文\"，用户改的标题/分组只在内存里，刷新就没了。\n这里沿用 `outline_store.save()`（每切片一行 + 快照），`source=\"user\"` 标记来源；\n指纹仍用**当前切片**（这样成文时 `outline_stale` 不会把用户编辑判成旧论文集）。\n服务端**重新校验**后才落盘，并把结构化问题回给前端。",
    "operationId": "survey_outline_put_api_v1_survey_outline_put",
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/outline/context": {
   "get": {
    "summary": "Survey Outline Context",
    "description": "**大纲编辑上下文**（v1.34.0 / P2）：论文清单（ckey→标题）+ 当前大纲 + 结构化校验。\n\n用户 2026-11-14：\"不知道哪里能改、也不知道该怎么改\" —— 根因是大纲面板只显示 ckey，\n既不告诉用户\"这篇是哪篇\"，也给不出\"哪些论文还没被分进任何子主题\"。\n只读；`papers` 走 `slices.load_papers_cached()`（冷 9 s / 热 0 ms，导入时失效）。",
    "operationId": "survey_outline_context_api_v1_survey_outline_context_get",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/runs/{run_id}": {
   "delete": {
    "summary": "Survey Run Delete",
    "description": "删除某个综述版本。\n\nv1.42.0（C2）：不存在 ⇒ **404**（旧实现 200 + `{\"ok\": false, \"error\": …}`，调用方分不清）。",
    "operationId": "survey_run_delete_api_v1_survey_runs__run_id__delete",
    "parameters": [
     {
      "name": "run_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Run Id"
      }
     },
     {
      "name": "force",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Force"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/runs/cleanup": {
   "post": {
    "summary": "Survey Runs Cleanup",
    "description": "**批量清理综述过渡版本**（第四十八轮 P1-6 / 扫描 C-03：全库最危险的数据入口）。\n\n旧实现：一次 POST 按 keep=5 删掉其余全部历史版本，**无 confirm、无 dry-run、\n无审计**，且被删版本不留副本 —— 点错一次即不可恢复、事后无从追查。\n\n现在的契约（三层）：\n  · `dry_run=true` → 200 + 影响清单（run_id/路径/大小/pin/current），文件与 DB 零变化；\n  · `confirm` 缺失或 false → **400** + 同一份影响清单 + hint（不删任何东西）；\n  · `confirm=true` → 真删；删除前写 `data/audit/survey_deletions.jsonl`，写不进去就中止。",
    "operationId": "survey_runs_cleanup_api_v1_survey_runs_cleanup_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/choose": {
   "post": {
    "summary": "Survey Choose",
    "operationId": "survey_choose_api_v1_survey_choose_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/pin": {
   "post": {
    "summary": "Survey Pin",
    "description": "置顶/取消置顶（v1.22.0：上限 4；返回 count/limit 供前端提示）。",
    "operationId": "survey_pin_api_v1_survey_pin_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/diff": {
   "get": {
    "summary": "Survey Diff",
    "operationId": "survey_diff_api_v1_survey_diff_get",
    "parameters": [
     {
      "name": "run_a",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Run A"
      }
     },
     {
      "name": "run_b",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Run B"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/propose": {
   "post": {
    "summary": "Survey Propose",
    "operationId": "survey_propose_api_v1_survey_propose_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/proposals": {
   "delete": {
    "summary": "Survey Proposals Delete",
    "description": "清掉**已过期**的提案（第四十四轮 D3）。\n\n用户反馈④：重新生成综述后，页面上还挂着 `outlook modify · 基于 v002`、`intro modify · 基于 v002`\n这类\"已过期\"卡片，既不能接受也不能删。它们的价值只在\"审计\"，留 1 条足够。\n这里：`stale_only=true` 只删\"基于更早版本\"的提案（保留最新 1 条审计），\n`stale_only=false` 时需显式 `force=true` 才删全部。",
    "operationId": "survey_proposals_delete_api_v1_survey_proposals_delete",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     },
     {
      "name": "stale_only",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": true,
       "title": "Stale Only"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "get": {
    "summary": "Survey Proposals",
    "operationId": "survey_proposals_api_v1_survey_proposals_get",
    "parameters": [
     {
      "name": "slug",
      "in": "query",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Slug"
      }
     },
     {
      "name": "decision",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Decision"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/decide": {
   "post": {
    "summary": "Survey Decide",
    "description": "裁决一条增量提案（accepted / rejected）。\n\nv1.39.1（第三十九轮 B45/B46）两处语义修复：\n· **B45**：`decision` 只接受 `accepted` / `rejected`。旧实现把非法值直接透给\n  `merge.decide` 里的 `raise ValueError`，接口层不接 ⇒ **HTTP 500**。\n  实测传 `\"accept\"`（少个 ed）就 500，前端只能看到\"服务器错误\"。\n· **B46**：`entry_id` 找不到时 `merge.decide` 返回 `False`，旧实现包成\n  `{\"ok\": false}` + **HTTP 200** —— 调用方分不清\"没这条提案\"与\"操作成功但没生效\"。\n  现在明确 **404**。",
    "operationId": "survey_decide_api_v1_survey_decide_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/apply": {
   "post": {
    "summary": "Survey Apply",
    "operationId": "survey_apply_api_v1_survey_apply_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/advice": {
   "get": {
    "summary": "Survey Advice",
    "operationId": "survey_advice_api_v1_survey_advice_get",
    "parameters": [
     {
      "name": "include_dismissed",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Include Dismissed"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/advice/analyze": {
   "post": {
    "summary": "Survey Advice Analyze",
    "operationId": "survey_advice_analyze_api_v1_survey_advice_analyze_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/survey/advice/dismiss": {
   "post": {
    "summary": "Survey Advice Dismiss",
    "operationId": "survey_advice_dismiss_api_v1_survey_advice_dismiss_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/cache": {
   "get": {
    "summary": "Cache List",
    "description": "v1.22.0（R21-③）：`stats` 是全表聚合（3.2 万行 → 9–11 s），默认走 30 s 记忆。\n\n页面首屏只需要\"有多少条/多大\"，几十秒的滞后无感；`fresh=1` 可强制重算。\n`limit` 默认从 100 降到 20（100 行在窄栏里也看不完，白读盘）。",
    "operationId": "cache_list_api_v1_cache_get",
    "parameters": [
     {
      "name": "task",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "",
       "title": "Task"
      }
     },
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 20,
       "title": "Limit"
      }
     },
     {
      "name": "fresh",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Fresh"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/cache/{key}": {
   "delete": {
    "summary": "Cache Rm",
    "operationId": "cache_rm_api_v1_cache__key__delete",
    "parameters": [
     {
      "name": "key",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Key"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/cache/purge": {
   "post": {
    "summary": "Cache Purge",
    "operationId": "cache_purge_api_v1_cache_purge_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/usage": {
   "get": {
    "summary": "Usage",
    "description": "**token 用量报表**（v1.24.0，R23-D：原 `/cost` 的金额口径已删除）。\n\n扫 27 万行调用记录，默认 120 s 记忆（`fresh=1` 强制重算）。",
    "operationId": "usage_api_v1_usage_get",
    "parameters": [
     {
      "name": "days",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 30,
       "title": "Days"
      }
     },
     {
      "name": "fresh",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Fresh"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/cost": {
   "get": {
    "summary": "Cost Alias",
    "description": "旧路径别名（兼容脚本）；返回的已是 **token** 口径，不含金额。",
    "operationId": "cost_alias_api_v1_cost_get",
    "parameters": [
     {
      "name": "days",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 30,
       "title": "Days"
      }
     },
     {
      "name": "fresh",
      "in": "query",
      "required": false,
      "schema": {
       "type": "boolean",
       "default": false,
       "title": "Fresh"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/import": {
   "post": {
    "summary": "Import Start",
    "description": "导入：{\"files\":[{\"name\":..,\"b64\":..}], \"arxiv\":[\"2401.00001\"], \"domain\":..,\n\"note\":\"none|tldr|full\", \"translate\":bool, \"target\":\"zh\"}",
    "operationId": "import_start_api_v1_import_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/import/upload": {
   "post": {
    "summary": "Import Upload",
    "description": "**逐文件上传**（v1.31.0 / 第 30 轮，C2 方案）。\n\n为什么不再用 base64 JSON：25 篇 / 87 MB 一次性 base64 后是 ~116 MB 的单请求，\n浏览器要在主线程里编码 + 序列化，客户端 30 s 超时先 abort，服务端却已经建了任务\n—— 用户实测连点 6 次就产生 6 个重复任务、150 次重复入库。\n这里改成**一个文件一个请求**（`application/octet-stream` + `X-Filename`），\n前端用 `XMLHttpRequest.upload.onprogress` 拿到**真实百分比**，\n全部传完再调 `/api/v1/import {staged:[...]}` 建任务。",
    "operationId": "import_upload_api_v1_import_upload_post",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/import/check": {
   "post": {
    "summary": "Import Check",
    "description": "重复入库预检（v1.27.0 S4）：返回每条是否已在库，供前端弹「该文献已在库中」。\n\n只读：不落盘、不建索引、不改库。`files` 只按文件名里的 arXiv 号识别。",
    "operationId": "import_check_api_v1_import_check_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/settings": {
   "get": {
    "summary": "Settings Get",
    "operationId": "settings_get_api_v1_settings_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   },
   "put": {
    "summary": "Settings Put",
    "description": "保存非密钥配置（含任务路由）。\n\nv1.17.0（R16-③）：**路由要校验\"模型属于该来源\"**。旧实现照单全收，于是\n\"deepseek 来源 + 南湖模型\"这种组合能存进去，运行期才 400（静默失败最难查）。\n现在写库前拦掉，并保持原配置不变。",
    "operationId": "settings_put_api_v1_settings_put",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/providers/{profile}": {
   "put": {
    "summary": "Provider Put",
    "operationId": "provider_put_api_v1_providers__profile__put",
    "parameters": [
     {
      "name": "profile",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Profile"
      }
     }
    ],
    "requestBody": {
     "required": true,
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "delete": {
    "summary": "Provider Delete",
    "description": "删除来源（v1.52.0：用户来源/内置来源统一语义）。\n\n- 404：来源不存在（含已删的 tombstone）；\n- 409 provider_in_use：仍被任务路由引用，返回 routes 列表；\n- 409 demo_builtin_provider：demo 唯一可用内置来源（先加一个再删）；\n- 409 last_provider：最后一个启用来源（先加/启用另一个再删）；\n- 200：写 raw 原文并清理 secrets；**内置默认来源**额外写 `provider_tombstones`，\n  防止下次读取默认配置时复活；用户来源不加 tombstone。",
    "operationId": "provider_delete_api_v1_providers__profile__delete",
    "parameters": [
     {
      "name": "profile",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Profile"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/providers/{profile}/check": {
   "post": {
    "summary": "Provider Check Now",
    "description": "真实连通性测试：拉 `/models`，返回延迟与模型数；错误分级 + 可操作 hint。\n\nv1.52.0：使用 fresh 生效配置（raw + secrets；`SS.current()` 在写配置后失效重载）；\n校验 base_url 与“指向应用自身端口”的自环；把 URLError/WinError/HTTP 状态翻成\n用户能执行的错误，而不是只回 `URLError: <urlopen error ...>`。",
    "operationId": "provider_check_now_api_v1_providers__profile__check_post",
    "parameters": [
     {
      "name": "profile",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Profile"
      }
     }
    ],
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "type": "object",
        "additionalProperties": true,
        "default": {},
        "title": "Payload"
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/providers": {
   "get": {
    "summary": "Providers List",
    "operationId": "providers_list_api_v1_providers_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/providers/check": {
   "post": {
    "summary": "Providers Check",
    "description": "连通性探测（v1.26.0：**用当前配置** + 支持\"只探未检测/过期的\"）。\n\nv1.25.0 之前这里有三个问题（用户报\"南湖显示未检测\"）：\n  ① 用启动快照 `s` → 改完配置后探测仍用旧配置（与 W62 同类）；\n  ② 只有手动点「测试连接」才会写 `provider_state`，**没有自动探测** → 新来源永远是\"未检测\"；\n  ③ 前端没有\"检测中\"这一态。\n现在：`cur = _live()`；`payload.only_stale=true` 时只探\"没有记录 / 超过 6h / 上次失败\"的来源，\n让设置页加载后自动补一次，把\"未检测\"变成\"检测中 → 已连通/失败\"。",
    "operationId": "providers_check_api_v1_providers_check_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/llm/status": {
   "get": {
    "summary": "Llm Status",
    "description": "v1.52.0：AI 能力快照（不联网、不返回任何 Key）；前端横幅/按钮据此前置提示。",
    "operationId": "llm_status_api_v1_llm_status_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/recommend": {
   "get": {
    "summary": "Recommend Today",
    "operationId": "recommend_today_api_v1_recommend_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/api/v1/recommend/run": {
   "post": {
    "summary": "Recommend Run",
    "description": "跑一期推荐。\n\nv1.39.1（第三十九轮 B47/B48）两处修复：\n1. **改用 `_live()` 而不是启动快照 `s`** —— 旧实现把进程启动时的 Settings 闭包进去，\n   于是设置页改了 `recommend.suppress_days` / `classics_enabled` 之后**跑推荐毫无变化**\n   （与 v1.24.0 修的\"路由热生效\"是同一类病灶：快照 vs 当前配置）；\n2. **把 `force` 透传下去** —— 旧实现收了 `{\"force\":true}` 但从不传给 `run_daily`，\n   于是当天已有缓存时永远返回旧结果，看起来\"点了没反应\"。",
    "operationId": "recommend_run_api_v1_recommend_run_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload",
        "default": {}
       }
      }
     }
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/profile/interest": {
   "get": {
    "summary": "Profile Interest Get",
    "operationId": "profile_interest_get_api_v1_profile_interest_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   },
   "post": {
    "summary": "Profile Interest Set",
    "description": "声明研究兴趣（stated）：门类 slug 列表 + 关键词。与导入/推荐/综述强联动。\n\nv1.14.0（P1-4）：**写后回读**再返回——前端拿返回值重绘，勾选就不会\"保存后消失\"；\n关键词在后端按 `, ， ; ； 、` 再规范化一次（前端切分不全）。",
    "operationId": "profile_interest_set_api_v1_profile_interest_post",
    "requestBody": {
     "content": {
      "application/json": {
       "schema": {
        "additionalProperties": true,
        "type": "object",
        "title": "Payload"
       }
      }
     },
     "required": true
    },
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/recommend/due": {
   "get": {
    "summary": "Recommend Due",
    "description": "这一期该不该跑（每周一/每日/每月节律，v1.13.0 D4）。",
    "operationId": "recommend_due_api_v1_recommend_due_get",
    "parameters": [
     {
      "name": "cadence",
      "in": "query",
      "required": false,
      "schema": {
       "type": "string",
       "default": "weekly",
       "title": "Cadence"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/recommend/history": {
   "get": {
    "summary": "Recommend History",
    "operationId": "recommend_history_api_v1_recommend_history_get",
    "parameters": [
     {
      "name": "limit",
      "in": "query",
      "required": false,
      "schema": {
       "type": "integer",
       "default": 30,
       "title": "Limit"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/recommend/history/{day}": {
   "get": {
    "summary": "Recommend History One",
    "operationId": "recommend_history_one_api_v1_recommend_history__day__get",
    "parameters": [
     {
      "name": "day",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Day"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   },
   "delete": {
    "summary": "Recommend History Delete",
    "description": "删除某一天的推荐结果。\n\nv1.42.0（第四十二轮 C6）：不存在 ⇒ **404**。旧实现 200 + `{\"deleted\": false}`，\n调用方（含脚本）分不清\"删掉了\"与\"本来就没有\"。",
    "operationId": "recommend_history_delete_api_v1_recommend_history__day__delete",
    "parameters": [
     {
      "name": "day",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Day"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}": {
   "get": {
    "summary": "Job",
    "operationId": "job_api_v1_jobs__job_id__get",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}/cancel": {
   "post": {
    "summary": "Job Cancel",
    "description": "**撤销**一个后台任务（v1.31.0 / 第 30 轮）。\n\n排队中的任务立刻置 `cancelled`；运行中的只打撤销请求，由任务自己在\n**步骤/页边界**停下（不强杀线程，避免半篇脏文档 / 半页脏译文）。",
    "operationId": "job_cancel_api_v1_jobs__job_id__cancel_post",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}/pause": {
   "post": {
    "summary": "Job Pause",
    "description": "暂停任务（v1.49.x）：协作式，安全边界停下；不产生半篇脏数据。",
    "operationId": "job_pause_api_v1_jobs__job_id__pause_post",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}/resume": {
   "post": {
    "summary": "Job Resume",
    "description": "继续已暂停任务（进程内配方 / 重启后从 retry_spec 白名单 factory 重建）。",
    "operationId": "job_resume_api_v1_jobs__job_id__resume_post",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}/retry": {
   "post": {
    "summary": "Job Retry",
    "description": "重试失败/暂停/中断任务（同配方新任务；已完成项由继承的检查点跳过）。",
    "operationId": "job_retry_api_v1_jobs__job_id__retry_post",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs/{job_id}/ack": {
   "post": {
    "summary": "Job Ack",
    "description": "确认失败（健康徽标不再统计）。",
    "operationId": "job_ack_api_v1_jobs__job_id__ack_post",
    "parameters": [
     {
      "name": "job_id",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Job Id"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  },
  "/api/v1/jobs": {
   "get": {
    "summary": "Job List",
    "operationId": "job_list_api_v1_jobs_get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/": {
   "get": {
    "summary": "Index",
    "description": "首页：注入构建指纹（v1.16.0，R14-P0）。\n\n`?v=<build>` 让浏览器把\"新前端\"当成新 URL；`window.__zjnoteBuild` 供前端与\n`/api/v1/health` 比对，不一致就自动刷新一次（用户永远看不到隔夜前端）。",
    "operationId": "index__get",
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     }
    }
   }
  },
  "/assets/{rest}": {
   "get": {
    "summary": "Assets",
    "operationId": "assets_assets__rest__get",
    "parameters": [
     {
      "name": "rest",
      "in": "path",
      "required": true,
      "schema": {
       "type": "string",
       "title": "Rest"
      }
     }
    ],
    "responses": {
     "200": {
      "description": "Successful Response",
      "content": {
       "application/json": {
        "schema": {}
       }
      }
     },
     "422": {
      "description": "Validation Error",
      "content": {
       "application/json": {
        "schema": {
         "$ref": "#/components/schemas/HTTPValidationError"
        }
       }
      }
     }
    }
   }
  }
 },
 "components": {
  "schemas": {
   "HTTPValidationError": {
    "properties": {
     "detail": {
      "items": {
       "$ref": "#/components/schemas/ValidationError"
      },
      "type": "array",
      "title": "Detail"
     }
    },
    "type": "object",
    "title": "HTTPValidationError"
   },
   "ValidationError": {
    "properties": {
     "loc": {
      "items": {
       "anyOf": [
        {
         "type": "string"
        },
        {
         "type": "integer"
        }
       ]
      },
      "type": "array",
      "title": "Location"
     },
     "msg": {
      "type": "string",
      "title": "Message"
     },
     "type": {
      "type": "string",
      "title": "Error Type"
     },
     "input": {
      "title": "Input"
     },
     "ctx": {
      "type": "object",
      "title": "Context"
     }
    },
    "type": "object",
    "required": [
     "loc",
     "msg",
     "type"
    ],
    "title": "ValidationError"
   }
  }
 }
}


## v1.50.0 契约增补（2026-12-14）

- `GET /api/v1/jobs/{id}`：job 行新增 `retry_of`、`operation_key`、`attempt_key`；`retry_of` 指向原 job，`operation_key` 在同一逻辑操作内稳定，`attempt_key` 每次 retry 新生成。
- `POST /api/v1/jobs/{id}/resume|retry`：不存在 → 404；`no_recipe`/`factory_error`/`not_paused`/`busy`/`active_attempt` → 409，响应体保留 `{ok:false, code, status, error}`；成功/已结束仍 200。
- `GET /api/v1/jobs/{id}` 的 checkpoint 为 v2：`{v:2,total,items,watermark,seq}`；`items` 是已完成 item_key 的稀疏集合（旧任务仅有 `next_idx` 时按连续前缀兼容）。
- 导入/增强结果新增 `total/succeeded/failed`；全失败时顶层同时带 `error`（`total>0 && succeeded==0 && failed>0 && !cancelled`）。
- CLI：`zjnote serve` 新增 `--allow-remote`；默认仅绑定回环，非回环未显式允许时退出码 2 并打印安全警告。
- 离线包：`zjnote-v1.50.0-offline.zip` 含根 `LICENSE/NOTICE/THIRD-PARTY-NOTICES.md` 与 `licenses/`；包内 `MANIFEST.md` 逐文件 sha256。

## v1.51.0 契约增补（2026-12-14）

- Demo 种子 `library/zjnote.json` 支持 `demo:true`：仅内置 `deepseek-official`，不出现南湖；用户自建来源保留。
- `DELETE /api/v1/providers/{profile}`：404 不存在；409 `provider_in_use`（routes 列表）/`last_provider`/`demo_builtin_provider`/`builtin_provider`；200 成功并同步删除 secrets。
- 年份字段新增附加元数据 `year_source`/`year_evidence`/`year_conflict`；API 现有 `year` 语义不变。
- 批量翻译/笔记/删除的 UI 行为：成功后立即关闭 modal、清空 selection；不改变 API 请求/响应形状。

## v1.51.1 契约增补（2026-12-14）

- `POST /api/v1/import/zotero`：导入后写 `documents` 行与 meta-only 元数据块（无 PDF 页/版面块），使条目立刻出现在 `/api/v1/papers` 与 `/api/v1/search`；返回新增 `warnings`（索引失败可观测）。
- `POST /api/v1/import/zotero/rollback`：同时清 meta-only 索引行与目录；已有 PDF/非 zotero-import 条目保留。
- 请求 `domain` 支持 `auto`（本地 taxonomy 按标题/摘要分类）与具体领域；空/auto 不确定落 `unclassified`。
- BibTeX 解析支持嵌套花括号（Better BibTeX 的 `{GPT-4}` 保护）；arXiv 编号从 `eprint`/URL 统一归一。


## v1.52.0 契约增补（2026-12-15）

- 新增 `GET /api/v1/llm/status`：返回任务能力快照（不联网、不含 Key）；无 Key/错误时前端横幅与各入口前置提示。
- AI 入口新增统一 409 错误体：`{ok:false, code:"llm_key_missing|llm_provider_disabled|llm_provider_missing|llm_model_missing|llm_route_missing|llm_auth_failed|llm_unreachable|llm_budget_exceeded", error, hint, missing_tasks, tasks}`；**不建 job**；纯元数据导入（note=none/translate=false/propose=false）与本地 OCR（translate=false）不拦。
- `/api/v1/import`：仅 `note=tldr/full` 或 `translate=true` 才排 enhance 后台任务；元数据导入不再创建空增强任务。
- 任务结果新增/明确：`ok=false + error`（批量翻译/笔记/问答/推荐/提案全部失败）、`partial`/`ai_failed`（部分失败）；不再以 done 伪装空产物。
- Provider：`DELETE /providers/{profile}` 允许删除内置来源并写 `provider_tombstones`；`provider_check` 支持请求体 `{base_url, api_key}` 测试未保存表单，但**更改 Base URL 时必须同时提供 Key**（不把已存 Key 发往新地址）；错误新增 `hint`/`health` 分级。
- `/doc/figures`：已有译文侧车且非 `force` 时不要求模型；`force=true`/需重算时仍走能力闸。

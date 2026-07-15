import os
import sys
import json
import tempfile
from typing import TypedDict, List
from pypdf import PdfReader
import shutil
from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

from langgraph.graph import StateGraph, START, END
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate

from dotenv import load_dotenv
load_dotenv()

os.environ["OPENAI_API_KEY"] = os.getenv("SILICONFLOW_API_KEY", "your-fallback-key-if-any")
os.environ["OPENAI_API_BASE"] = "https://api.siliconflow.cn"

llm = ChatOpenAI(
    model="deepseek-ai/DeepSeek-V3",
    temperature=0.0,
    max_retries=5
)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(CURRENT_DIR, "knowledge_base_v2.json")
print(f"[System] 数据库绝对路径已强行锁定为: {DB_PATH}")


class KGAgentState(TypedDict):
    filename: str
    raw_text: str
    domain: str
    nodes: list
    edges: list
    status: str

def kg_extractor_node(state: KGAgentState) -> dict:
    print(f"\n[Node 1] 正在驱动 DeepSeek-V3 智能提炼文献领域并抽取实体...")
    truncated_text = state["raw_text"][:6000]

    prompt = ChatPromptTemplate.from_messages([
        ("system", """你是一个前沿学术图谱构建专家。请阅读以下从学术文献中提取的文本，完成以下任务：
        1. 提炼出这篇文献最核心的【主研究领域】（例如：图神经网络、大语言模型、计算机视觉、强化学习等，字数控制在 2-6 字）。
        2. 识别并提取出文本中的核心学术实体及关联关系。

        【硬性输出格式规范】：
        1. 必须输出标准的 JSON 格式，严禁包含任何 Markdown 语法标记（如 ```json 等包裹字符）。
        2. 确保节点（nodes）中的 'id' 在你的返回列表中是唯一的。
        3. 必须严格按照以下 JSON 骨架返回，不要返回任何多余的解释文字：
        {{
            "domain": "提取出的核心研究领域",
            "nodes": [
                {{"id": "唯一英文或中文标识", "label": "直观的中文展示名称"}}
            ],
            "edges": [
                {{"source": "源节点id", "target": "目标节点id", "label": "关系描述"}}
            ]
        }}"""),
        ("human", "【学术文献片段如下】:\n{raw_text}")
    ])

    chain = prompt | llm
    try:
        response = chain.invoke({"raw_text": truncated_text})
        content = response.content.strip()

        if content.startswith("```"):
            content = content.split("\n", 1)[1]
        if content.endswith("```"):
            content = content.rsplit("\n", 1)[0]
        content = content.strip()

        graph_data = json.loads(content)
        return {
            "filename": state["filename"],
            "raw_text": state["raw_text"],
            "domain": graph_data.get("domain", "前沿交叉研究"),
            "nodes": graph_data.get("nodes", []),
            "edges": graph_data.get("edges", []),
            "status": "success"
        }
    except Exception as e:
        print(f"大模型学术图谱提取失败，原因: {e}")
        return {"filename": state["filename"], "raw_text": state["raw_text"], "domain": "", "nodes": [], "edges": [],
                "status": "failed"}


def kg_validator_node(state: KGAgentState) -> dict:
    print(f"\n[Node 2] 正在校验图谱数据合规性...")
    nodes = state.get("nodes", [])
    edges = state.get("edges", [])

    existing_node_ids = {n["id"] for n in nodes}
    cleaned_nodes = list(nodes)

    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")
        if source and source not in existing_node_ids:
            cleaned_nodes.append({"id": source, "label": source})
            existing_node_ids.add(source)
        if target and target not in existing_node_ids:
            cleaned_nodes.append({"id": target, "label": target})
            existing_node_ids.add(target)

    return {"nodes": cleaned_nodes, "edges": edges}


workflow = StateGraph(KGAgentState)
workflow.add_node("Extractor", kg_extractor_node)
workflow.add_node("Validator", kg_validator_node)
workflow.add_edge(START, "Extractor")
workflow.add_edge("Extractor", "Validator")
workflow.add_edge("Validator", END)
agent_app = workflow.compile()


def load_db():
    default_structure = {"documents": [], "nodes": [], "edges": []}
    if not os.path.exists(DB_PATH):
        return default_structure
    try:
        with open(DB_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return default_structure
            for key in default_structure:
                if key not in data:
                    data[key] = []
            return data
    except Exception:
        return default_structure


def save_db(data):
    with open(DB_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)



@app.post("/api/upload")
async def upload_files(files: List[UploadFile] = File(...)):
    db = load_db()
    uploaded_names = []

    for file in files:
        if not file.filename.endswith(".pdf"):
            continue

        filename = file.filename
        uploaded_names.append(filename)

        temp_dir = tempfile.gettempdir()
        temp_pdf_path = os.path.join(temp_dir, filename)

        try:
            with open(temp_pdf_path, "wb") as f:
                shutil.copyfileobj(file.file, f)

            print(f"\n[PDF Reader] 正在提取 {filename} 中的文本内容...")
            reader = PdfReader(temp_pdf_path)
            extracted_text = ""
            for page in reader.pages:
                extracted_text += page.extract_text() or ""

            if not extracted_text.strip():
                raise ValueError("PDF 解析结果为空，可能是扫描件或图片格式。")

            print(f"[PDF Reader] 成功提取文本长度: {len(extracted_text)} 字符")

            doc_short = filename.replace(".pdf", "")
            node_id = f"文献:{doc_short}"

            initial_inputs = {
                "filename": filename,
                "raw_text": extracted_text,
                "domain": "",
                "nodes": [],
                "edges": [],
                "status": ""
            }

            print(f"\n[Agent Trigger] 启动学术图谱生成工作流...")
            final_state = agent_app.invoke(initial_inputs)

            if final_state.get("status") == "success":
                new_nodes = final_state.get("nodes", [])
                new_edges = final_state.get("edges", [])

                domain_name = final_state.get("domain", "前沿交叉研究")
                domain_node_id = f"领域:{domain_name}"

                if filename not in db["documents"]:
                    db["documents"].append(filename)

                if not any(n["id"] == node_id for n in db["nodes"]):
                    db["nodes"].append({
                        "id": node_id,
                        "label": f"📄 {doc_short}"
                    })

                if not any(n["id"] == domain_node_id for n in db["nodes"]):
                    db["nodes"].append({
                        "id": domain_node_id,
                        "label": f"🧠 {domain_name}",
                        "source_doc": filename
                    })

                existing_node_ids = {n["id"] for n in db["nodes"]}
                for node in new_nodes:
                    if node["id"] not in existing_node_ids:
                        node["source_doc"] = filename
                        db["nodes"].append(node)
                        existing_node_ids.add(node["id"])

                for edge in new_edges:
                    if not any(e["source"] == edge["source"] and e["target"] == edge["target"] for e in db["edges"]):
                        edge["source_doc"] = filename
                        db["edges"].append(edge)

                if not any(e["source"] == node_id and e["target"] == domain_node_id for e in db["edges"]):
                    db["edges"].append({
                        "source": node_id,
                        "target": domain_node_id,
                        "label": "归属领域",
                        "source_doc": filename
                    })

                save_db(db)
                print(
                    f"动态领域【{domain_name}】学术图谱合并成功！生成节点：{len(new_nodes)} 个，关系：{len(new_edges)} 条。")
            else:
                raise HTTPException(status_code=500, detail="大模型未能从文献中提取有效实体关系。")

        except Exception as e:
            import traceback
            traceback.print_exc()
            raise HTTPException(status_code=500, detail=f"文件 {filename} 处理故障: {str(e)}")

        finally:
            if os.path.exists(temp_pdf_path):
                os.remove(temp_pdf_path)

    save_db(db)
    return {"message": "学术文献实体图谱分析完成", "uploaded": uploaded_names}


@app.get("/api/documents")
async def get_documents():
    db = load_db()
    return db.get("documents", [])


@app.get("/api/graph")
async def get_graph():
    db = load_db()
    nodes = db.get("nodes", [])
    edges = db.get("edges", [])

    existing_node_ids = {n["id"] for n in nodes}
    sanitized_nodes = list(nodes)

    for edge in edges:
        source = edge.get("source")
        target = edge.get("target")

        if source and source not in existing_node_ids:
            sanitized_nodes.append({
                "id": source,
                "label": source,
                "source_doc": edge.get("source_doc", "")
            })
            existing_node_ids.add(source)

        if target and target not in existing_node_ids:
            sanitized_nodes.append({
                "id": target,
                "label": target,
                "source_doc": edge.get("source_doc", "")
            })
            existing_node_ids.add(target)

    import random
    final_nodes = []
    for n in sanitized_nodes:
        node_copy = dict(n)
        node_copy["x"] = random.randint(100, 700)
        node_copy["y"] = random.randint(100, 500)
        final_nodes.append(node_copy)

    return {
        "nodes": final_nodes,
        "edges": edges
    }


@app.post("/api/graph/clear")
async def clear_graph():
    default_structure = {"documents": [], "nodes": [], "edges": []}
    try:
        save_db(default_structure)
        print("[System] 知识图谱已一键物理清空！")
        return {"status": "success", "message": "图谱已彻底重置清空"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"重置失败: {str(e)}")


@app.delete("/api/documents")
async def delete_document(filename: str = Query(..., description="要删除的PDF文件名")):
    db = load_db()
    if filename in db["documents"]:
        db["documents"].remove(filename)

        doc_short = filename.replace(".pdf", "")
        target_node_id = f"文献:{doc_short}"

        db["nodes"] = [
            n for n in db["nodes"]
            if n["id"] != target_node_id and n.get("source_doc") != filename
        ]

        db["edges"] = [
            e for e in db["edges"]
            if e["source"] != target_node_id and e["target"] != target_node_id and e.get("source_doc") != filename
        ]

        active_node_ids = set()
        for edge in db["edges"]:
            active_node_ids.add(edge["source"])
            active_node_ids.add(edge["target"])

        db["nodes"] = [n for n in db["nodes"] if n["id"] in active_node_ids or n["id"].startswith("文献:")]

        save_db(db)
        print(f"[System] 文档 {filename} 及其级联抽取的全部实体已彻底被物理抹除！")
        return {"status": "success", "message": f"{filename} 级联实体及关系已物理下架"}

    raise HTTPException(status_code=404, detail=f"未找到文档: {filename}")


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8000,
        reload=True,
        reload_includes=["main.py"]
    )
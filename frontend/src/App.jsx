import React, { useState, useEffect, useRef } from 'react';
import { Graph } from '@antv/g6';
import axios from 'axios';
import { Upload, Trash2, Database, RefreshCw, Layers, ShieldAlert } from 'lucide-react';

const API_BASE = "http://localhost:8000/api";

export default function App() {
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(false);
  const graphContainerRef = useRef(null);
  const graphRef = useRef(null);

  const renderGraph = (graphData) => {
    if (!graphContainerRef.current) return;
    if (graphRef.current) {
      graphRef.current.destroy();
    }

    const width = graphContainerRef.current.clientWidth > 100
      ? graphContainerRef.current.clientWidth
      : 800;
    const height = graphContainerRef.current.clientHeight > 100
      ? graphContainerRef.current.clientHeight
      : 600;

    const graph = new Graph({
      container: graphContainerRef.current,
      width,
      height,
      data: graphData,
      layout: {
        type: 'force',
        preventOverlap: true,
        nodeSize: 35,
        linkDistance: 180,
      },
      node: {
        style: {
          size: 35,
          type: 'circle',
          fill: '#111827',
          stroke: '#14b8a6',
          lineWidth: 2,

          labelText: (d) => d.label || d.data?.label || '',
          labelFill: '#ffffff',
          labelFontSize: 12,
          labelPlacement: 'bottom',
        },
      },
      edge: {
        style: {
          stroke: '#374151',
          lineWidth: 2,
          endArrow: true,
          labelText: (d) => d.label || d.data?.label || '',
          labelFill: '#9ca3af',
          labelFontSize: 10,
          labelBackground: true,
          labelBackgroundFill: '#1f2937',
        },
      },
      behaviors: ['drag-canvas', 'zoom-canvas', 'drag-element'],
    });

    graph.render();
    graphRef.current = graph;
  };

  const refreshData = async () => {
    try {
      const docsRes = await axios.get(`${API_BASE}/documents`);
      setDocuments(docsRes.data);

      const graphRes = await axios.get(`${API_BASE}/graph`);
      const g6Data = {
        nodes: graphRes.data.nodes,
        edges: graphRes.data.edges.map((e, index) => ({
          id: `edge-${index}`,
          source: e.source,
          target: e.target,
          label: e.label,
        })),
      };
      renderGraph(g6Data);
    } catch (err) {
      console.error("同步后端数据失败", err);
    }
  };

  useEffect(() => {
    refreshData();
    const handleResize = () => {
      if (graphRef.current && graphContainerRef.current) {
        graphRef.current.changeSize(
          graphContainerRef.current.clientWidth,
          graphContainerRef.current.clientHeight
        );
      }
    };
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  const handleUpload = async (e) => {
    const files = e.target.files;
    if (!files.length) return;
    setLoading(true);

    const formData = new FormData();
    formData.append("files", files[0]);

    try {
      await axios.post(`${API_BASE}/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' }
      });
      await refreshData();
    } catch (err) {
      alert("上传并解析失败");
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteDoc = async (filename) => {
    if (!window.confirm(`确定要从知识图谱中物理移除 [${filename}] 吗？`)) return;
    try {
      await axios.delete(`${API_BASE}/documents`, {
        params: { filename: filename }
      });
      await refreshData();
    } catch (err) {
      console.error("删除失败详情:", err);
      alert(`精准移除失败，原因: ${err.response?.data?.detail || err.message}`);
    }
  };

  const handleClearGraph = async () => {
    if (!window.confirm("🚨 警告：确定要彻底清空知识图谱和所有文档记录吗？此操作不可逆！")) return;
    try {
      const response = await axios.post(`${API_BASE}/graph/clear`);
      if (response.data.status === 'success') {
        alert("图谱已成功清空归零！");
        await refreshData();
      }
    } catch (err) {
      console.error("清空图谱失败", err);
      alert("清空图谱失败，请检查后端运行状态");
    }
  };

  return (
    <div style={{
      display: 'flex',
      height: '100vh',
      width: '100vw',
      backgroundColor: '#0f172a',
      color: '#f1f5f9',
      overflow: 'hidden',
      fontFamily: 'sans-serif',
      boxSizing: 'border-box',
      margin: 0,
      padding: 0
    }}>
      {/* 左侧控制栏 */}
      <div style={{
        width: '380px',
        backgroundColor: '#020617',
        borderRight: '1px solid #1e293b',
        padding: '24px',
        display: 'flex',
        flexDirection: 'column',
        boxSizing: 'border-box',
        height: '100vh',
        justifyContent: 'space-between',
        position: 'relative'
      }}>

        <div style={{
          flexShrink: 0,
          borderBottom: '1px solid #1e293b',
          paddingBottom: '20px',
          marginBottom: '20px'
        }}>
          {/* Logo */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px', marginBottom: '20px' }}>
            <Database style={{ color: '#2dd4bf', width: '32px', height: '32px' }} />
            <div>
              <h1 style={{ fontSize: '18px', fontWeight: 'bold', margin: 0, tracking: '0.05em' }}>Enterprise KG Engine</h1>
              <p style={{ fontSize: '11px', color: '#64748b', margin: '2px 0 0 0' }}>L4级 工业级自愈演进平台</p>
            </div>
          </div>

          <button
            onClick={handleClearGraph}
            style={{
              width: '100%',
              backgroundColor: '#ef4444',
              color: '#ffffff',
              border: 'none',
              borderRadius: '8px',
              padding: '14px',
              fontSize: '14px',
              fontWeight: 'bold',
              cursor: 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '8px',
              boxSizing: 'border-box',
              boxShadow: '0 4px 12px rgba(239, 68, 68, 0.4)',
              transition: 'all 0.2s'
            }}
            onMouseOver={(e) => {
              e.currentTarget.style.backgroundColor = '#dc2626';
            }}
            onMouseOut={(e) => {
              e.currentTarget.style.backgroundColor = '#ef4444';
            }}
          >
            <ShieldAlert style={{ width: '16px', height: '16px' }} />
            彻底清空全量图谱 (重置系统)
          </button>
        </div>

        {/* ==================== 2. 可滚动区 ==================== */}
        <div style={{
          flex: 1,
          overflowY: 'auto',
          paddingRight: '4px',
          display: 'flex',
          flexDirection: 'column',
          gap: '24px'
        }}>
          {/* 上传区域 */}
          <div>
            <label style={{
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              width: '100%',
              height: '110px',
              border: '2px dashed #334155',
              borderRadius: '8px',
              cursor: 'pointer',
              backgroundColor: '#0f172a',
              boxSizing: 'border-box'
            }}>
              <div style={{ textAlign: 'center', padding: '10px' }}>
                <Upload style={{ width: '24px', height: '24px', color: '#94a3b8', marginBottom: '4px' }} />
                <p style={{ fontSize: '13px', color: '#94a3b8', fontWeight: '600', margin: 0 }}>追加非结构化文档</p>
                <p style={{ fontSize: '11px', color: '#64748b', margin: '2px 0 0 0' }}>支持拖拽或选择 PDF</p>
              </div>
              <input type="file" style={{ display: 'none' }} accept=".pdf" onChange={handleUpload} disabled={loading} />
            </label>
            {loading && (
              <div style={{ marginTop: '8px', fontSize: '12px', color: '#2dd4bf', display: 'flex', alignItems: 'center', gap: '6px' }}>
                <RefreshCw style={{ animation: 'spin 1s linear infinite', width: '14px', height: '14px' }} />
                <span>知识图谱增量催化消歧中...</span>
              </div>
            )}
          </div>

          {/* 文档列表 */}
          <div>
            <h2 style={{
              fontSize: '11px',
              fontWeight: '600',
              color: '#94a3b8',
              marginBottom: '12px',
              textTransform: 'uppercase',
              letterSpacing: '0.1em',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              margin: 0
            }}>
              <Layers style={{ width: '14px', height: '14px', color: '#2dd4bf' }} />
              当前活跃图源 ({documents.length})
            </h2>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginTop: '8px' }}>
              {documents.length === 0 ? (
                <p style={{ fontSize: '11px', color: '#475569', fontStyle: 'italic', margin: 0 }}>暂无注入文档</p>
              ) : (
                documents.map((doc, idx) => (
                  <div key={idx} style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '8px 12px',
                    backgroundColor: '#0f172a',
                    borderRadius: '6px',
                    border: '1px solid #1e293b',
                    boxSizing: 'border-box'
                  }}>
                    <span style={{ fontSize: '11px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', width: '80%' }}>{doc}</span>
                    <button
                      onClick={() => handleDeleteDoc(doc)}
                      style={{
                        background: 'none',
                        border: 'none',
                        cursor: 'pointer',
                        color: '#64748b',
                        padding: 0
                      }}
                      onMouseOver={(e) => e.currentTarget.style.color = '#f87171'}
                      onMouseOut={(e) => e.currentTarget.style.color = '#64748b'}
                    >
                      <Trash2 style={{ width: '14px', height: '14px' }} />
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>

        {/* ==================== 3. 绝对置底区 ==================== */}
        <div style={{
          flexShrink: 0,
          fontSize: '11px',
          color: '#334155',
          borderTop: '1px solid #1e293b',
          paddingTop: '12px',
          marginTop: '12px'
        }}>
          存储介质：本地 JSON  <br />
          前端引擎：React 18 + AntV G6
        </div>
      </div>

      {/* 右侧：动态图谱画布 */}
      <div style={{ flex: 1, position: 'relative', backgroundColor: '#0f172a', height: '100%' }}>
        <div style={{
          position: 'absolute',
          top: '24px',
          left: '24px',
          zIndex: 10,
          backgroundColor: 'rgba(2, 6, 23, 0.8)',
          backdropFilter: 'blur(8px)',
          padding: '8px 16px',
          borderRadius: '8px',
          border: '1px solid #1e293b'
        }}>
          <span style={{ fontSize: '12px', color: '#2dd4bf', fontWeight: '600', letterSpacing: '0.1em' }}>实时交互图谱</span>
        </div>
        <div ref={graphContainerRef} style={{ width: '100%', height: '100%' }} />
      </div>
    </div>
  );
}
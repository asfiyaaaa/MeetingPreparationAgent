"""Small utilities shared by every tier.

Deliberately dependency-free (standard library only) so it can be copied into
both container images without dragging the MCP server's Graph dependencies into
the backend, or vice versa.
"""

FROM python:3.11-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential nginx gettext-base \
    && rm -rf /var/lib/apt/lists/*

COPY . /app

RUN pip install --no-cache-dir .

COPY deploy/nginx.conf.template /etc/nginx/templates/word-mcp.conf.template
COPY deploy/start.sh /app/start.sh

# Transport HTTP locale (dietro nginx) + subset tool per deployment remoti.
ENV MCP_TRANSPORT=streamable-http MCP_HOST=127.0.0.1 MCP_PORT=8000 PORT=8000 \
    WORD_FILES_PATH=/app/documents \
    WORD_MCP_ENABLED_TOOLS="create_document,copy_document,get_document_info,get_document_text,get_document_outline,list_available_documents,add_paragraph,add_heading,add_table,add_page_break,search_and_replace,find_text_in_document,replace_paragraph_block_below_header,protect_document,add_footnote_to_document,get_all_comments"

EXPOSE 8081

CMD ["/bin/sh", "/app/start.sh"]

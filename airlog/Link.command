#!/bin/sh
if "$HOME/Library/Application Support/AirLab/AirLabInbox" --choose; then
    echo '기록 파일을 연결했습니다. 공기 일지에서 상태를 확인하세요.'
else
    echo '파일 선택을 취소했거나 연결할 수 없습니다. 기존 연결은 유지됩니다.'
fi

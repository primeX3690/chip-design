module axi4_lite_interconnect #(
    parameter integer MASTERS = 2,
    parameter integer SLAVES = 2,
    parameter integer ADDR_WIDTH = 16,
    parameter integer DATA_WIDTH = 32,
    parameter integer REGION_BITS = 12
) (
    input wire clk, rst,
    input wire [MASTERS-1:0] m_awvalid, m_wvalid, m_arvalid, m_bready, m_rready,
    input wire [MASTERS*ADDR_WIDTH-1:0] m_awaddr, m_araddr,
    input wire [MASTERS*3-1:0] m_awprot, m_arprot,
    input wire [MASTERS*DATA_WIDTH-1:0] m_wdata,
    input wire [MASTERS*(DATA_WIDTH/8)-1:0] m_wstrb,
    output reg [MASTERS-1:0] m_awready, m_wready, m_arready, m_bvalid, m_rvalid,
    output reg [MASTERS*2-1:0] m_bresp, m_rresp,
    output reg [MASTERS*DATA_WIDTH-1:0] m_rdata,
    output reg [SLAVES-1:0] s_awvalid, s_wvalid, s_arvalid, s_bready, s_rready,
    output reg [SLAVES*ADDR_WIDTH-1:0] s_awaddr, s_araddr,
    output reg [SLAVES*3-1:0] s_awprot, s_arprot,
    output reg [SLAVES*DATA_WIDTH-1:0] s_wdata,
    output reg [SLAVES*(DATA_WIDTH/8)-1:0] s_wstrb,
    input wire [SLAVES-1:0] s_awready, s_wready, s_arready, s_bvalid, s_rvalid,
    input wire [SLAVES*2-1:0] s_bresp, s_rresp,
    input wire [SLAVES*DATA_WIDTH-1:0] s_rdata
);
    localparam integer STRB = DATA_WIDTH/8;
    localparam integer MW = MASTERS == 1 ? 1 : $clog2(MASTERS);
    localparam integer SW = $clog2(SLAVES+1);
    localparam [2:0] IDLE=0, COLLECT=1, SEND=2, RESPONSE=3, DECODE_ERROR=4;
    reg [2:0] wstate, rstate;
    reg [MW-1:0] wm, rm;
    reg [SW-1:0] ws, rs;
    reg [ADDR_WIDTH-1:0] wa, ra;
    reg [2:0] wp, rp;
    reg [DATA_WIDTH-1:0] wd;
    reg [STRB-1:0] wb;
    reg have_aw, have_w;

    function automatic [SW-1:0] slave;
        input [ADDR_WIDTH-1:0] address;
        reg [ADDR_WIDTH-1:0] page;
        begin
            page = address >> REGION_BITS;
            slave = page < SLAVES ? page : SLAVES;
        end
    endfunction

    always @* begin
        m_awready=0; m_wready=0; m_arready=0; m_bvalid=0; m_rvalid=0;
        m_bresp=0; m_rresp=0; m_rdata=0;
        s_awvalid=0; s_wvalid=0; s_arvalid=0; s_bready=0; s_rready=0;
        s_awaddr=0; s_araddr=0; s_awprot=0; s_arprot=0; s_wdata=0; s_wstrb=0;
        case (wstate)
          COLLECT: begin m_awready[wm]=!have_aw; m_wready[wm]=!have_w; end
          SEND: begin
              s_awvalid[ws]=have_aw; s_wvalid[ws]=have_w;
              s_awaddr[ws*ADDR_WIDTH+:ADDR_WIDTH]=wa; s_awprot[ws*3+:3]=wp;
              s_wdata[ws*DATA_WIDTH+:DATA_WIDTH]=wd; s_wstrb[ws*STRB+:STRB]=wb;
          end
          RESPONSE: begin m_bvalid[wm]=s_bvalid[ws]; m_bresp[wm*2+:2]=s_bresp[ws*2+:2]; s_bready[ws]=m_bready[wm]; end
          DECODE_ERROR: begin m_bvalid[wm]=1; m_bresp[wm*2+:2]=2'b11; end
          default: begin end
        endcase
        case (rstate)
          COLLECT: m_arready[rm]=1;
          SEND: begin s_arvalid[rs]=1; s_araddr[rs*ADDR_WIDTH+:ADDR_WIDTH]=ra; s_arprot[rs*3+:3]=rp; end
          RESPONSE: begin
              m_rvalid[rm]=s_rvalid[rs]; m_rresp[rm*2+:2]=s_rresp[rs*2+:2];
              m_rdata[rm*DATA_WIDTH+:DATA_WIDTH]=s_rdata[rs*DATA_WIDTH+:DATA_WIDTH]; s_rready[rs]=m_rready[rm];
          end
          DECODE_ERROR: begin m_rvalid[rm]=1; m_rresp[rm*2+:2]=2'b11; end
          default: begin end
        endcase
    end

    integer m;
    always @(posedge clk) begin
        if (rst) begin
            wstate<=IDLE; rstate<=IDLE; wm<=0; rm<=0; ws<=0; rs<=0;
            wa<=0; ra<=0; wp<=0; rp<=0; wd<=0; wb<=0; have_aw<=0; have_w<=0;
        end else begin
            case (wstate)
              IDLE: for (m=MASTERS-1; m>=0; m=m-1)
                  if (m_awvalid[m] || m_wvalid[m]) begin wm<=m; wstate<=COLLECT; end
              COLLECT: begin
                  if (m_awvalid[wm] && m_awready[wm]) begin
                      wa<=m_awaddr[wm*ADDR_WIDTH+:ADDR_WIDTH]; wp<=m_awprot[wm*3+:3];
                      ws<=slave(m_awaddr[wm*ADDR_WIDTH+:ADDR_WIDTH]); have_aw<=1;
                  end
                  if (m_wvalid[wm] && m_wready[wm]) begin
                      wd<=m_wdata[wm*DATA_WIDTH+:DATA_WIDTH]; wb<=m_wstrb[wm*STRB+:STRB]; have_w<=1;
                  end
                  if (have_aw && have_w) wstate <= ws == SLAVES ? DECODE_ERROR : SEND;
              end
              SEND: begin
                  if (s_awvalid[ws] && s_awready[ws]) have_aw<=0;
                  if (s_wvalid[ws] && s_wready[ws]) have_w<=0;
                  if ((!have_aw || s_awready[ws]) && (!have_w || s_wready[ws])) wstate<=RESPONSE;
              end
              RESPONSE, DECODE_ERROR: if (m_bvalid[wm] && m_bready[wm]) begin
                  have_aw<=0; have_w<=0; wstate<=IDLE;
              end
              default: wstate <= IDLE;
            endcase
            case (rstate)
              IDLE: for (m=MASTERS-1; m>=0; m=m-1)
                  if (m_arvalid[m]) begin rm<=m; rstate<=COLLECT; end
              COLLECT: if (m_arvalid[rm]) begin
                  ra<=m_araddr[rm*ADDR_WIDTH+:ADDR_WIDTH]; rp<=m_arprot[rm*3+:3];
                  rs<=slave(m_araddr[rm*ADDR_WIDTH+:ADDR_WIDTH]);
                  rstate<=slave(m_araddr[rm*ADDR_WIDTH+:ADDR_WIDTH]) == SLAVES ? DECODE_ERROR : SEND;
              end
              SEND: if (s_arready[rs]) rstate<=RESPONSE;
              RESPONSE, DECODE_ERROR: if (m_rvalid[rm] && m_rready[rm]) rstate<=IDLE;
              default: rstate<=IDLE;
            endcase
        end
    end
endmodule

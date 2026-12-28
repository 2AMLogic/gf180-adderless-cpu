// Decoder control: a parity-shaped function of one opcode word and a
// register word.  It is the same Boolean function as a sum bit, but no
// carry chain of two data words stands behind it.  Must pass with the
// opcode declared a control word, and must pass on the rule alone (both
// operands are bits of the opcode word).
module decode_parity (input wire [7:0] op, input wire [7:0] a,
                      output wire [1:0] y);
    wire [7:0] rs = a ^ {7'b0, op[0]};
    assign y[0] = op[5] ^ op[0] ^ (op[1] & op[2]);
    assign y[1] = op[4] ^ a[3] ^ (op[6] & op[7]) ^ rs[2];
endmodule
